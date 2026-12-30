"""Secondary audit. Closed 1-minute prints at fixed copper exits, never a new entry or screen."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from datetime import UTC, datetime, date
from functools import lru_cache
import argparse
import fcntl
import resource
import signal
import subprocess
import sys
import time

import hp_collect as base
from hp_paths import prior, market, settlement, action_at
from hp_rules import HERE, RUNTIME, CU, DAYS, read, require, publish, src
from next_overlap import stamp

FILE = HERE / "open-study.json"
CONFIG = read(FILE)
CLOCKS = CONFIG["arms"]
STAGE = RUNTIME / "opens"
SOURCE = HERE / "minute-check.json.gz"
require(
    list(CLOCKS) == ["audit-F", "FN21", "FN22"]
    and CONFIG["products"] == [CU]
    and CONFIG["seconds"] == [60, 300]
    and CONFIG["after"] == "4dbd11e"
    and CONFIG["observational"]
    and CONFIG["local_only"]
    and all(not CONFIG[q] for q in ("change_weekly", "order_authority", "promotion_eligible", "raw_persistence")),
    "SCOPE",
)


def allowed():
    base.allowed()
    require(not any((STAGE / key).exists() for key in ("PAUSE", "BLOCKED")), "PAUSED")
    use = read(HERE / CONFIG["approved"])
    require(
        set(CONFIG["seconds"]) <= set(use["seconds"]) and CONFIG["sdk"] == use["sdk"] and CU in use["products"], "GRANT"
    )


@lru_cache(maxsize=1)
def sources():
    inputs = (FILE, HERE / "hp_open_source.py", base.INDEX, HERE / "hp_paths.py", HERE / CONFIG["approved"])
    return {str(p.resolve().relative_to(base.s.ROOT)): src.digest(p) for p in inputs}


@lru_cache(maxsize=1)
def opportunities():
    """Only prices underlying scheduled Friday orders need an extra minute-level check."""
    found = {}
    obj = read(base.INDEX)
    require(obj["inputs"] == base.provenance(), "BASE")
    for n, batch in enumerate(base.BATCHES):
        path = base.part(base.SAVED, n)
        require(src.digest(path) == obj["parts"][n]["digest"], "DIGEST")
        for i, row in enumerate(read(path)["series"], batch[0]):
            record = row["markets"].get(CU)
            if not record or not record["event"]:
                continue
            e = record["event"]
            for k, (mode, at, _) in CLOCKS.items():
                u = e["paths"][mode]["base"]
                if isinstance(u, str) or u["reason"] not in ("calendar", "night"):
                    continue
                trace = e["logs"][mode]
                day = stamp(u["end"])[:10]
                j = DAYS.index(u["through"])
                require(
                    u["end"] == market.minute(day, at) == trace["planned"]
                    and date.fromisoformat(day).weekday() == 4
                    and i <= j <= i + 12
                    and e["distance"] == u["r"]
                    and not u["gap"]
                    and u["tie"] == 0,
                    "PLANNED",
                )
                found[i, k] = dict(
                    i=i, j=j, k=k, side=e["side"], symbol=e["month"], friday=day, stop=trace["stop"], u=u
                )
    require(len(found) == 77 and len({v["friday"] for v in found.values()}) == 28, "SCOPE_EXITS")
    return found


@lru_cache(maxsize=1)
def jobs():
    """Bounded SDK lookbacks, grouped by nearby Friday and contract."""
    groups = []
    for v in sorted(opportunities().values(), key=lambda e: (e["i"], e["j"], e["k"])):
        if not groups or max(v["j"], groups[-1]["through"]) - groups[-1]["first"] > 16:
            groups.append(dict(first=v["i"], through=v["j"], events=[]))
        q = groups[-1]
        q["through"] = max(q["through"], v["j"])
        q["events"].append((v["i"], v["k"]))
    require(all(q["through"] - q["first"] <= 16 for q in groups), "LOOKBACK")
    return groups


def cross(tape, five, at):
    """Only validate agreement at the five-minute boundary. No aggregate is passed to the exit rule."""
    v = five[at]
    bars = [tape[j] for j in range(at, at + 5)]
    values = [
        bars[0][2],
        max(a[3] for a in bars),
        min(a[4] for a in bars),
        bars[-1][5],
        sum(a[6] for a in bars),
        bars[-1][7],
    ]
    require(values == v[2:8] and v[6] > 0, "MINUTE_AGGREGATE")


def charges(event, op, price):
    _, _, shock = market.costs(CU)
    return [[*settlement(CU, DAYS, event["i"], event["j"], op, price, event["side"]), shock]]


def check_open(event, tape, five):
    u = event["u"]
    _, at, waits = CLOCKS[event["k"]]
    for stamp_at in (u["start"], *range(u["end"], u["end"] + max(waits) + 1, 5)):
        cross(tape, five, stamp_at)
    op = tape[u["start"]][2]
    v = tape[u["end"]]
    fee, rate, _ = market.costs(CU)
    require(tape[u["start"]][6] > 0 and v[6] > 0, "OPENING")
    require(
        (v[2] - op) * event["side"] * fee.mult == sum(map(sum, u["marks"]))
        and u["costs"] == charges(event, op, v[2])
        and u["margin"] >= prior.ceil(max(op, v[2]) * fee.mult * rate, 10000)
        and event["stop"] >= -u["r"]
        and at == u["end"] % 1440,
        "OPEN_PROOF",
    )
    return op


def delayed(event, tape, op, wait):
    """Only the additional waiting time changes. The pre-existing protective order has priority at gaps."""
    u = event["u"]
    side = event["side"]
    fee, rate, _ = market.costs(CU)
    mult = fee.mult
    tick = market.grid(CU, u["through"])
    stop = side * op + event["stop"] // mult
    require(event["stop"] % (tick * mult) == 0 and wait in CLOCKS[event["k"]][2], "GRID")
    # The preceding five-minute trace includes the planned opening mark. Append observations after it.
    patch = {k: deepcopy(u[k]) for k in ("end", "reason", "gap", "margin", "worst", "costs", "thin")}
    diary = deepcopy(u["trace"][-1])
    end = u["end"] + wait
    for minute in range(u["end"], end + 1):
        row = tape[minute]
        require(row[0] == minute and all(p % tick == 0 for p in row[2:6]), "LABEL")
        if not row[6]:
            require(minute != end, "EMPTY_OPEN")
            continue
        opening = side * row[2]
        low = side * row[4 if side > 0 else 3]
        high = side * row[3 if side > 0 else 4]
        # An opening order acts before the range of the newly opened minute is known.
        result = action_at(low, high, opening, stop, None, u["reason"] if minute == end else "", 0)
        value = ((result[0] * side if result else row[5]) - op) * side * mult
        if value < diary[1]:
            diary[:2] = [minute, value]
        if value > diary[3]:
            diary[2:4] = [minute, value]
        diary[-1] = minute
        if result:
            signed, reason, gap, tie = result
            price = signed * side
            require(not tie and (minute == end or reason == "stop"), "EXIT")
            patch.update(
                end=minute,
                reason=reason,
                gap=gap,
                costs=charges(event, op, price),
                margin=max(patch["margin"], prior.ceil(price * rate * mult, 10000)),
                worst=min(patch["worst"], value),
                last_trace=diary,
                last_mark=value - sum(map(sum, u["marks"][:-1])),
                thin=int(bool(u["thin"] or (wait and (row[6] < 5 or row[3] == row[4])))),
            )
            return patch
        patch["worst"] = min(patch["worst"], (low - side * op) * mult)
        patch["margin"] = max(patch["margin"], prior.ceil(row[3] * rate * mult, 10000))
    raise ValueError("UNEXECUTED")


def applied(u, changes):
    v = deepcopy(u)
    v["marks"][-1][0] = changes["last_mark"]
    v["trace"][-1] = changes["last_trace"]
    v.update({k: amount for k, amount in changes.items() if not k.startswith("last_")})
    return v


def prove(v, patch, delay):
    u = v["u"]
    test = applied(u, patch)
    if not delay:
        require(test == u, "BASELINE")
    require(
        test["through"] == u["through"]
        and test["trace"][-1][-1] == test["end"]
        and u["end"] <= test["end"] <= u["end"] + delay
        and test["margin"] >= u["margin"]
        and test["worst"] <= u["worst"]
        and test["reason"] in ("stop", u["reason"])
        and (test["end"] == u["end"] + delay or test["reason"] == "stop")
        and test["costs"][0][::2][:2] == u["costs"][0][::2][:2]
        and test["costs"][0][4:] == u["costs"][0][4:],
        "PATCH",
    )
    if test["reason"] == "stop":
        net = sum(map(sum, test["marks"]))
        require(net <= v["stop"] and test["gap"] == int(net < v["stop"]), "STOP")


def check_batch(n, doc):
    batch = jobs()[n]
    require(
        doc["n"] == n
        and doc["through"] == DAYS[batch["through"]]
        and [(s["i"], s["k"]) for s in doc["samples"]] == batch["events"],
        "ORDER",
    )
    count = 0
    for sample in doc["samples"]:
        k = sample["k"]
        v = opportunities()[sample["i"], k]
        require(set(map(int, sample["patch"])) == set(CLOCKS[k][2]), "DELAYS")
        for lag, patch in sample["patch"].items():
            prove(v, patch, int(lag))
            count += 1
    return count


def part(n):
    return STAGE / f"{n:02}.json.gz"


def worker(n):
    signal.alarm(420)
    allowed()
    require(not SOURCE.exists() and read(STAGE / "inputs.json") == sources(), "LOCK")
    job = jobs()[n]
    days = DAYS[job["through"]]
    records = [opportunities()[key] for key in job["events"]]
    contracts = sorted({e["symbol"] for e in records})
    pace = src.Pacer()
    tapes = {}
    with market.history(days, CONFIG["kind"]) as api:
        src.specs(api, dict.fromkeys(contracts, CU))
        for code in contracts:
            first = min(r["i"] for r in records if r["symbol"] == code)
            span = (job["through"] - first + 4) * market.COUNT[CU] * 15
            require(span <= 10000, "SIZE")

            def load(seconds):
                data = api.get_kline_serial(code, seconds, data_length=span // (seconds // 60))
                rows = src.bars(data, market.minute(DAYS[first]), market.minute(days, 901), seconds)
                return {row[0]: row for row in rows.tolist()}

            tapes[code] = load(60), load(300)
            pace.pace()
    samples = []
    for v in records:
        tape, five = tapes[v["symbol"]]
        op = check_open(v, tape, five)
        patches = {str(wait): delayed(v, tape, op, wait) for wait in CLOCKS[v["k"]][2]}
        samples.append(dict(i=v["i"], k=v["k"], patch=patches))
    doc = dict(n=n, through=days, samples=samples)
    check_batch(n, doc)
    allowed()
    pace.pace()
    publish(part(n), doc)


def fetch(n):
    if part(n).exists():
        check_batch(n, read(part(n)))
        return
    src.log("Minute checks", n, "of", len(jobs()), "through", DAYS[jobs()[n]["through"]])
    for attempt in (1, 2):
        p = subprocess.run(
            [sys.executable, "-B", __file__, "--worker", str(n)],
            stdout=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=440,
            text=True,
            check=False,
        )
        if p.returncode == 0:
            break
        for line in p.stdout.splitlines():
            if " STOP " in line:
                src.log("worker", line)
        if "denial_or_quota True" in p.stdout:
            publish(STAGE / "BLOCKED", b"Provider access review required.\n")
            raise ValueError("DENIAL")
        require(
            attempt == 1
            and not part(n).exists()
            and any(q in p.stdout for q in ("Timeout", "ConnectionClosed", "ConnectionReset")),
            "WORKER_STOP",
        )
        time.sleep(8)
    check_batch(n, read(part(n)))


def archive(verify=True):
    doc = (
        read(SOURCE)
        if verify
        else dict(
            inputs=sources(),
            parts=[read(part(n)) for n in range(len(jobs()))],
            closed=datetime.now(UTC).isoformat(),
            peak_mib=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
            // (1048576 if sys.platform == "darwin" else 1024),
        )
    )
    require(doc["inputs"] == sources() and len(doc["parts"]) == len(jobs()), "SOURCE")
    checks = sum(check_batch(n, v) for n, v in enumerate(doc["parts"]))
    data = {(e["i"], e["k"]): e["patch"] for v in doc["parts"] for e in v["samples"]}
    count = Counter(k for i, k in data)
    require(set(data) == set(opportunities()) and count == {"audit-F": 28, "FN21": 25, "FN22": 24}, "EXITS")
    publish(SOURCE, doc, verify)
    src.log("Checked", dict(count), "delayed clocks", checks)
    return data


def collect():
    if SOURCE.exists():
        return archive()
    STAGE.mkdir(parents=True, exist_ok=True)
    with (STAGE / "open.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        allowed()
        publish(STAGE / "inputs.json", sources())
        for n in range(len(jobs())):
            allowed()
            fetch(n)
        archive(False)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--collect", action="store_true")
    mode.add_argument("--worker", type=int)
    args = cli.parse_args()
    if args.check:
        archive()
    elif args.worker is not None:
        src.scoped(lambda: worker(args.worker))
    else:
        src.scoped(collect)
