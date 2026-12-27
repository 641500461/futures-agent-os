"""Rebuild the occupied slot, risk checks and daily cash directly from decision receipts."""

from __future__ import annotations

import argparse
from collections import Counter, deque
from focus_rules import (
    DAYS,
    YEARS,
    DESK,
    HERE,
    PRODUCTS,
    KEYS,
    PLAN,
    PP,
    CU,
    HOG,
    source,
    src,
    prior,
    require,
    read,
    publish,
)
from focus_walk import load_until
from focus_eval import RESULT, OFFSET, CASES, BOTH
from focus_source import anchors, compare
from spread_audit import LAST, VARIANTS, check_result
from spread_account import WALK

OUTPUT = HERE / "checks.json"


def audit_paths(rows):
    out = {}
    info = read(HERE / "collection.json")["coverage"]
    for p in PRODUCTS:
        checks = Counter()
        for ix, r in enumerate(rows):
            d = DAYS[ix]
            require(r["day"] == d, "DATE")
            historical, hog = anchors(YEARS.index(int(d[:4])))[d]
            q = r["markets"][p]
            if isinstance(q, str):
                require(p not in historical or (p == PP and "T" not in historical[p]["ready"]), "MISSING")
                continue
            require(p in historical and ix >= 62 and ix not in LAST, "ELIGIBILITY")
            checks["ready"] += 1
            facts = historical[p]["facts"]
            for k in ("d20", "am", "weekly", "q", "am_net", "build", "escape"):
                require((int(facts[k] > 0) - int(facts[k] < 0)) == q["facts"][k], "EARLIER_DIRECTION")
            if p == CU:
                require(facts["nr"] == q["facts"]["nr"] and facts["bw"] == q["facts"]["rank"], "COPPER_RANK")
            e = q["event"]
            compare(p, q["codes"], e, hog if p == HOG else historical[p]["signals"], checks)
            if not e:
                continue
            require(e["months"] == [prior.lots(p, d)[0]] == [prior.lots(p, DAYS[ix - 1])[0]], "CURRENT_MONTH")
            require(e["risk"] > 0 and e["reserve"] > 0 and sorted(e["paths"]) == sorted(VARIANTS), "PLAN")
            for tag, path in e["paths"].items():
                age = DESK[p]["age"]
                cap = {"shorter": age * 3 // 4, "longer": age * 5 // 4}.get(tag, age)
                why = check_result(path, tag, ix, cap, [p], e["months"])
                require(why != "unresolved", "UNRESOLVED")
                checks[tag + "_" + why] += 1
                checks["paths"] += 1
        meta = info[p]
        require(
            checks["paths"] == len(VARIANTS) * meta[KEYS[p][0]]
            and all(checks[k] == meta[k] for k in ("old_dates", "old_triggers", "ready")),
            "TAPE_CENSUS",
        )
        out[p] = checks
    return out


def priced(e, case):
    raw = {
        "delay": "delay",
        "combined": "delay",
        "shorter": "shorter",
        "longer": "longer",
        "reverse": "reverse",
        "quarter": "quarter",
    }.get(case, "base")
    path = e["paths"][raw]
    if isinstance(path, str):
        require(path in ("empty", "band"), "FROZEN_EXIT")
        return path
    (charges,) = path["costs"]
    stress = case in ("combined", "stress")
    two = stress or case == "double"
    a, b, c, d, tick, exit_tick, multiplier = charges
    opens, closes = (c, d) if two else (a, b)
    if stress:
        opens *= multiplier
        closes *= multiplier
    gross = [m[0] for m in path["marks"]]
    net = gross.copy()
    net[0] -= opens + tick * (1 + two)
    net[-1] -= closes + exit_tick * (1 + two)
    thin = max(0, sum(net)) if case == "thin" and path["thin"] else 0
    net[-1] -= thin
    return dict(
        net=net,
        gross=sum(gross),
        fee=opens + closes,
        slip=(1 + two) * (tick + exit_tick),
        penalty=thin,
        end=path["through"],
    )


def active(day, entry, choices):
    if entry["key"] != WALK:
        return entry["key"], entry["tier"]
    pick = choices[day[:4]]["picked"]
    if pick is None:
        return None, None
    name, cash = pick.split("-")
    return name, int(cash)


def post(rows, p, row, choices, case, period="metrics"):
    """Post only today's amount. A pending close prevents a fresh order that day."""
    offset = OFFSET if period == "recent" or row["key"] == WALK else 0
    m = row[period][case]
    wallet = peak = source.START
    draw = 0
    pending = deque()
    counts = Counter()
    stats = Counter()
    daily = []
    trades = {}
    years = Counter()
    statuses = {}
    for i in range(offset, len(rows)):
        today = rows[i]
        d = today["day"]
        key, tier = active(d, row, choices)
        obs = today["markets"][p]
        event = None if not key or isinstance(obs, str) or key not in obs["codes"] else obs["event"]
        if event:
            stats["signals"] += 1
        if pending:
            require(key is not None, "UNFUNDED_ROLLOVER")
            stage = "occupied"
            if event:
                stats["held"] += 1
        elif key is None:
            stage = "cash"
        elif not event:
            stage = "unavailable" if isinstance(obs, str) else "idle"
        else:
            bp = tier // 100
            limit = min(1000000, 100 * tier, wallet // 100, wallet * bp // 10000)
            if event["risk"] > limit:
                stage = "budget"
            elif event["reserve"] > wallet:
                stage = "capital"
            else:
                calc = priced(event, case)
                if isinstance(calc, str):
                    stage = calc
                else:
                    stage = "trades"
                    before = wallet
                    begin = i
                    mature = calc["end"]
                    pending.extend(calc["net"])
                    for field in ("fee", "gross", "slip", "penalty"):
                        stats[field] += calc[field]
        if event:
            statuses[i] = stage
        counts[stage] += 1
        change = pending.popleft() if pending else 0
        wallet += change
        daily.append(change)
        years[d[:4]] += change
        peak = max(peak, wallet)
        draw = max(draw, peak - wallet)
        if stage in ("occupied", "trades") and not pending:
            require(mature == d and DAYS[begin][:4] == d[:4], "MATURITY")
            trades[begin] = wallet - before
            stats["breach"] += int(before - wallet > limit)
    require(not pending and counts == Counter(m["stages"]) and len(trades) == m["trades"], "POSTING_COUNT")
    require(dict(years) == m["annual"] and wallet - source.START == m["net"] == sum(trades.values()), "POSTED_EQUITY")
    require(
        draw == m["dd"]
        and all(stats[k] == m[k] for k in ("fee", "slip", "penalty", "gross", "signals", "held", "breach")),
        "DAILY_POSTINGS",
    )
    return dict(ledger=trades, status=statuses, daily=daily)


def verify_all(rows, results, pace):
    tally = Counter()
    for p in PRODUCTS:
        book = results[p]
        paired = {}
        for tag, record in book["accounts"].items():
            for period in ("metrics", "recent"):
                if period == "recent" and tag == WALK:
                    continue
                for case in CASES if period == "metrics" else BOTH:
                    z = post(rows, p, record, book["choices"], case, period)
                    if case in BOTH and period == "metrics":
                        paired[tag, case] = z
                    tally["entries"] += len(z["ledger"])
                    tally["days"] += len(z["daily"])
                    tally["scenarios"] += 1
            if pace:
                pace.pace()
        for pair in book["pairs"].values():
            case = pair["case"]
            a, b = (paired[f"{pair[k]}-{pair['tier']}", case] for k in ("parent", "child"))
            before, after = a["ledger"], b["ledger"]
            require(
                sorted(before.keys() - after.keys()) == pair["removed"]
                and sorted(after.keys() - before.keys()) == pair["added"],
                "MEMBERSHIP",
            )
            require(sum(after.values()) - sum(before.values()) == pair["delta"], "INCREMENT")
            tally["pairs"] += 1
    require(
        tally["scenarios"] == len(CASES) * PLAN["inference"]["family"] + 2 * PLAN["inference"]["fixed"], "POPULATION"
    )
    return tally


def run(check=False):
    rows = load_until(YEARS[-1] + 1)
    pace = src.Pacer()
    paths = audit_paths(rows)
    pace.pace()
    ledger = verify_all(rows, read(RESULT)["products"], pace)
    publish(OUTPUT, dict(paths=paths, posting=ledger), check)
    print(dict(ledger))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
