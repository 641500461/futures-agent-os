"""Freeze selection on development files first. Then score both chronological halves.

No access to a provider, model, database or execution component. Input receipts
contain only derived labels, never source bars. Rerunning is deterministic.
"""

import argparse
from collections import Counter
from decimal import Decimal
import gzip
import hashlib
import json
import random

from historical import LATENCIES
from futures_agent_os.agent_orchestration.bar_candidate import ARMS
from stream import PLAN, PROTOCOL, HERE, OUT, COSTS, digest, write_once

ZERO = Decimal("0")
STRESS = ("0", "1", "2")
DAYS = OUT / "days"
CAP = Decimal("998.664087")


def sha(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def segments(dates):
    return [
        [d for d in dates if PLAN["sample"][0] <= d <= PLAN["train_end"]],
        [d for d in dates if PLAN["train_end"] < d <= PLAN["first_test_end"]],
        [d for d in dates if PLAN["first_test_end"] < d <= PLAN["sample"][1]],
    ]


def unique_rows(rows):
    dates = [row["trading_day"] for row in rows]
    if dates != sorted(set(dates)) or len({x["instrument"] for x in rows}) != 1:
        raise ValueError("INCONSISTENT_DAY_SEQUENCE")
    return rows


def read_rows(folder, instrument, dates):
    rows = []
    for day in dates:
        row = json.loads((folder / instrument / (day + ".json")).read_text())
        if row["instrument"] != instrument or row["trading_day"] != day:
            raise ValueError("MISBOUND_DAY_RECEIPT")
        rows.append(row)
    return unique_rows(rows)


def aggregate(rows, arm, delay, *, halted=False):
    totals = {k: ZERO for k in STRESS}
    wins = losses = flat = gaps = unresolved = matched = breaches = halted_dates = 0
    peak = drawdown = gain = loss = opposite = ZERO
    daily = []
    ambiguous = 0
    exits = Counter()
    rejected = Counter()
    directions = Counter()
    for row in rows:
        if halted:
            halted_dates += 1
            daily.append(None)
            continue
        path = row["arms"][arm]["trials"][str(delay)]
        rejected.update(path["rejections"])
        trade = path["trade"]
        if not trade:
            daily.append("0")
            continue
        if trade["status"] != "CLOSED":
            halted = True
            unresolved += 1
            daily.append(None)
            continue
        for k in STRESS:
            totals[k] += Decimal(trade["net"][k])
        net = Decimal(trade["net"]["1"])
        daily.append(str(net))
        exits[trade["exit"]] += 1
        ambiguous += int(trade["ambiguous"])
        directions[trade["direction"]] += 1
        gaps += int(trade["gap"])
        breaches += int(net < -CAP)
        wins += int(net > 0)
        losses += int(net < 0)
        flat += int(net == 0)
        gain += max(ZERO, net)
        loss -= min(ZERO, net)
        peak = max(peak, totals["1"])
        drawdown = max(drawdown, peak - totals["1"])
        if trade["opposite"]["status"] == "CLOSED":
            matched += 1
            opposite += Decimal(trade["opposite"]["net"]["1"])
    return dict(
        closed=wins + losses + flat,
        ambiguous=ambiguous,
        win=wins,
        loss=losses,
        flat=flat,
        unresolved=unresolved,
        halted_dates=halted_dates,
        net={k: str(totals[k]) for k in STRESS},
        profit_factor=str(gain / loss) if loss else None,
        drawdown_cny=str(drawdown),
        exits=dict(exits),
        directions=dict(directions),
        rejected=dict(rejected),
        gap_trades=gaps,
        breaches=breaches,
        matched=matched,
        opposite=str(opposite),
        daily=daily,
    )


def pick(train):
    if not train or any(not PLAN["sample"][0] <= x["trading_day"] <= PLAN["train_end"] for x in train):
        raise ValueError("TRAINING_DATES_REQUIRED")
    scores = {arm: aggregate(train, arm, 180) for arm in ARMS}
    feasible = [a for a, s in scores.items() if s["closed"] >= 12 and not s["unresolved"]]
    chosen = max(feasible or ARMS, key=lambda a: Decimal(scores[a]["net"]["1"]))
    return dict(
        arm=chosen,
        eligible=bool(feasible) and Decimal(scores[chosen]["net"]["1"]) > 0,
        training_sha256=sha(train),
        scores=scores,
    )


def bootstrap(daily):
    if not daily or None in daily:
        return None
    series = list(map(Decimal, daily))
    n = len(series)
    rng = random.Random(20261222)

    def sums(k):
        return [sum((series[(i + j) % n] for j in range(k)), ZERO) for i in range(n)]

    blocks = sums(5)
    tail = sums(n % 5)
    results = []
    for _ in range(10000):
        total = sum((blocks[rng.randrange(n)] for _ in range(n // 5)), ZERO)
        if n % 5:
            total += tail[rng.randrange(n)]
        results.append(total / n)
    return sorted(results)[49]


def overview(rows, arm, prior=()):
    info = dict(
        dates=len(rows),
        observed=sum(all(x["phase_minutes"].values()) and x["higher"] is not None for x in rows),
        complete_dates=sum(all(x["phase_minutes"].values()) for x in rows),
        source_minutes=sum(x["source_minutes"] for x in rows),
        phase_minutes=sum(sum(x["phase_minutes"].values()) for x in rows),
        missing_ids=sum(x["missing_ids"] for x in rows),
        backwards=sum(x["backwards"] for x in rows),
        slots=sum(x["slots"] for x in rows),
        ready=sum(x["ready"] for x in rows),
        candidates=sum(x["arms"][arm]["candidates"] for x in rows),
    )
    for field in ("directions", "reasons"):
        ctr = Counter()
        for x in rows:
            ctr.update(x["arms"][arm][field])
        info[field] = dict(ctr)
    info["paths"] = {
        str(delay): aggregate(
            rows,
            arm,
            delay,
            halted=any(
                (r["arms"][arm]["trials"][str(delay)]["trade"] or {}).get("status") == "UNRESOLVED" for r in prior
            ),
        )
        for delay in LATENCIES
    }
    return info


def decide(selection, train, a, b):
    if not (train and a and b) or pick(train) != selection:
        raise ValueError("SELECTION_OR_COHORT_CHANGED")
    arm = selection["arm"]
    dev = overview(train, arm)
    x = overview(a, arm, train)
    y = overview(b, arm, train + a)
    combined = overview(a + b, arm, train)
    main = combined["paths"]["180"]
    lower = bootstrap(main["daily"])
    rejected = []

    def require(ok, reason):
        if not ok:
            rejected.append(reason)

    require(selection["eligible"], "DEVELOPMENT_NOT_QUALIFIED")
    for segment, value in (("DEV", dev), ("FIRST", x), ("SECOND", y)):
        require(value["observed"] * 10 >= 9 * value["dates"], segment + "_COVERAGE")
        require(not value["missing_ids"] and not value["backwards"], segment + "_SOURCE_CONTINUITY")
        path = value["paths"]["180"]
        if segment != "DEV":
            require(path["closed"] >= 10, segment + "_FEWER_THAN_10")
            require(Decimal(path["net"]["1"]) > 0, segment + "_NONPOSITIVE")
        require(not any(p["unresolved"] or p["halted_dates"] for p in value["paths"].values()), segment + "_UNCLOSED")
    require(
        main["matched"] == main["closed"] and Decimal(main["net"]["1"]) > Decimal(main["opposite"]), "OPPOSITE_CONTROL"
    )
    require(Decimal(main["net"]["2"]) > 0, "TWO_TICKS_NONPOSITIVE")
    require(Decimal(combined["paths"]["240"]["net"]["1"]) > 0, "DELAY_240_NONPOSITIVE")
    require(not main["gap_trades"], "OBSERVATION_GAP")
    require(not main["breaches"], "LOSS_OVER_CAP")
    require(lower is not None and lower > 0, "BLOCK_LOWER_BOUND")
    return dict(
        status="HOLD" if rejected else "RESEARCH_PASS",
        arm=arm,
        reasons=rejected,
        lower_mean_cny=str(lower) if lower is not None else None,
        development=dev,
        first=x,
        second=y,
        test=combined,
        alternate={a2: overview(a + b, a2, train) for a2 in ARMS if a2 != arm},
    )


def freeze(folder=DAYS):
    dates = segments(json.loads((folder / "calendar.json").read_text()))[0]
    return dict(protocol=PROTOCOL, train_dates=dates, instruments={i: pick(read_rows(folder, i, dates)) for i in COSTS})


def evaluate(selection, calendar, rows):
    groups = segments(calendar)
    if (
        selection["protocol"] != PROTOCOL
        or selection["train_dates"] != groups[0]
        or set(rows) != set(COSTS)
        or set(selection["instruments"]) != set(COSTS)
    ):
        raise ValueError("INVALID_FROZEN_COHORT")
    report = {}
    for i, items in rows.items():
        if [r["trading_day"] for r in unique_rows(items)] != sum(groups, []) or items[0]["instrument"] != i:
            raise ValueError("WRONG_HOLDOUT_OR_SCOPE")
        splits = [[r for r in items if r["trading_day"] in dates] for dates in groups]
        report[i] = decide(selection["instruments"][i], *splits)
    return dict(
        protocol=PROTOCOL,
        selection_sha256=sha(selection),
        receipts_sha256=sha(rows),
        instruments=report,
        calendar=groups,
        execution_authority=False,
    )


def validate_protocol():
    if (
        digest(HERE / "protocol.json") != PROTOCOL
        or digest(HERE / "costs.json") != PLAN["costs_sha256"]
        or digest(HERE / "historical-use.json") != PLAN["source_sha256"]
    ):
        raise ValueError("PROTOCOL_PREIMAGE_CHANGED")


def validate_identity(identity):
    from futures_agent_os.agent_orchestration import bar_candidate as engine

    if identity != dict(
        protocol=PROTOCOL,
        algorithm=digest(engine.__file__),
        historical=digest(HERE / "historical.py"),
        stream=digest(HERE / "stream.py"),
        sdk="3.10.2",
    ):
        raise ValueError("HISTORICAL_ALGORITHM_CHANGED")


def verified_report():
    validate_protocol()
    selection = json.loads((HERE / "selection.json").read_text())
    obj = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))
    validate_identity(obj["identity"])
    results = evaluate(selection, obj["calendar"], obj["rows"])
    if json.loads((HERE / "results.json").read_text()) != results:
        raise ValueError("RESULT_MISMATCH")
    return results


def displayed_net(path, stress=None):
    if path["unresolved"] or path["halted_dates"]:
        return "INTERRUPTED"
    if not path["closed"]:
        return "NO_CLOSED_TRADES"
    return path["net"] if stress is None else path["net"][stress]


def partial(instrument, step):
    folder = OUT / "research-only"
    folder.mkdir(exist_ok=True)
    train, x, y = segments(json.loads((DAYS / "calendar.json").read_text()))
    chosen = folder / (instrument + "-training.json")
    training = read_rows(DAYS, instrument, train)
    if step == "freeze":
        selection = pick(training)
        write_once(chosen, selection)
        print(instrument, selection["arm"], selection["eligible"])
        for arm, score in selection["scores"].items():
            print(arm, score["closed"], displayed_net(score, "1"))
        return
    selection = json.loads(chosen.read_text())
    if pick(training) != selection:
        raise ValueError("TRAINING_CHANGED")
    item = decide(selection, training, read_rows(DAYS, instrument, x), read_rows(DAYS, instrument, y))
    write_once(folder / (instrument + "-result.json"), item)
    print(instrument, item["arm"], item["status"], item["reasons"])
    for segment in ("first", "second", "test"):
        block = item[segment]
        path = block["paths"]["180"]
        print(segment, block["candidates"], path["closed"], path["win"], displayed_net(path), path["rejected"])
    paths = item["test"]["paths"]
    print("test_60s", displayed_net(paths["60"]), "test_240s", displayed_net(paths["240"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["freeze", "score", "verify"])
    parser.add_argument("--instrument", choices=sorted(COSTS))
    args = parser.parse_args()
    validate_protocol()
    if args.step != "verify":
        validate_identity(json.loads((DAYS / "identity.json").read_text()))
    if args.instrument:
        if args.step == "verify":
            parser.error("Verification requires the complete offline cohort")
        partial(args.instrument, args.step)
        return
    chosen = HERE / "selection.json"
    if args.step == "freeze":
        write_once(chosen, freeze())
        return
    selection = json.loads(chosen.read_text())
    archive = HERE / "derived.json.gz"
    if args.step == "score":
        if freeze() != selection:
            raise ValueError("TRAINING_CHANGED")
        calendar = json.loads((DAYS / "calendar.json").read_text())
        rows = {i: read_rows(DAYS, i, sum(segments(calendar), [])) for i in COSTS}
        reduced = gzip.compress(
            json.dumps(
                dict(identity=json.loads((DAYS / "identity.json").read_text()), calendar=calendar, rows=rows),
                sort_keys=True,
                separators=(",", ":"),
            ).encode(),
            mtime=0,
        )
        if archive.exists() and gzip.decompress(archive.read_bytes()) != gzip.decompress(reduced):
            raise ValueError("DERIVED_DATA_CHANGED")
        if not archive.exists():
            archive.write_bytes(reduced)
        write_once(HERE / "results.json", evaluate(selection, calendar, rows))
    results = verified_report()
    for name, item in sorted(results["instruments"].items()):
        p = item["test"]["paths"]["180"]
        print(name, item["arm"], item["status"], item["test"]["candidates"], p["closed"], displayed_net(p, "1"))


if __name__ == "__main__":
    main()
