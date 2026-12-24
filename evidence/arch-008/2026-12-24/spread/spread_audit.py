"""Offline validation of all hypothetical paths, including opportunities excluded by every cap."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from functools import lru_cache
from spread_source import DAYS, PRODUCTS, HERE, SPECIAL, MEDIUM, INDEX, prior, market, require, read, publish, src
from spread_signals import DESIGN, PEERS, squeeze, KEYS
from spread_collect import assemble, DEST, windows, part
from swing_tape import labels

LAST = {i for i, d in enumerate(DAYS) if i + 1 == len(DAYS) or DAYS[i + 1][:4] != d[:4]}
VARIANTS = ("base", "delay", "shorter", "longer", "reverse", "quarter")


@lru_cache
def trading_times(p, j):
    width = prior.lots(p, DAYS[j])[1]
    return frozenset(t + offset for t in labels(DAYS[j], width, DAYS[j - 1]) for offset in (0, 5, 10))


def deliveries(p, key, i):
    day = DAYS[i]
    a = prior.lots(p, day)[0]
    kind = DESIGN[key][1]
    if kind == "pair":
        b = PEERS[p][0]
        return [p, b], [a, prior.lots(b, day)[0]]
    if kind == "curve":
        return [p, p], [a, market.next_month(p, a, day)]
    return [p], [a]


def check_result(row, kind, i, age, products, months):
    if isinstance(row, str):
        require(row in ("empty", "band", "unresolved"), "STATUS")
        return row
    n = len(months)
    d = DAYS[i]
    positions = row["marks"]
    j = INDEX[row["through"]]
    require(j - i == len(positions) - 1 and DAYS[j][:4] == d[:4] and 0 <= j - i <= age, "CASH_DATES")
    require(
        row["start"] == market.minute(d, 645 if kind == "delay" else 630) and row["end"] >= row["start"], "ENTRY_CLOCK"
    )
    require(all(row["end"] in trading_times(p, j) for p in products), "COMMON_CLOCK")
    require(row["end"] % (15 if kind == "quarter" else 5) == 0, "EXIT_CLOCK")
    require(row["worst"] <= min(0, sum(map(sum, positions))) and row["margin"] > 0 and row["tie"] == 0, "CAPITAL_RANGE")
    require(len(row["costs"]) == n and all(len(v) == n for v in positions), "CASH_SHAPE")
    roll = False
    for h, (p, s) in enumerate(zip(products, months, strict=True)):
        if h == 0 or products[0] != p:
            require(all(prior.lots(p, DAYS[m])[0] == s for m in range(i - 1, j)), "OLD_DELIVERY")
            roll |= prior.lots(p, DAYS[j])[0] != s
        op, cl, op2, cl2, t1, t2, scale = row["costs"][h]
        fee, rate, shock = market.costs(p)
        require(t1 == fee.mult * market.grid(p, d) and t2 == fee.mult * market.grid(p, DAYS[j]), "COST_TICK")
        require(scale == shock and min(op, cl, op2, cl2) >= 0 and rate > 0, "COST_MODEL")
        require(all(v[h] % (fee.mult * market.grid(p, DAYS[i + k])) == 0 for k, v in enumerate(positions)), "CASH_GRID")
    reason = row["reason"]
    require(reason in (("stop", "roll", "time", "cut") if n == 1 else ("spread", "roll", "time", "cut")), "KIND")
    if reason == "roll":
        require(roll, "UNSCHEDULED_ROLL")
    if roll:
        require(reason in ("stop", "spread", "roll"), "POST_ROLL_HOLD")
    if reason == "cut":
        require(j in LAST and row["end"] >= market.minute(DAYS[j], 885), "BAD_CUTOFF")
    if reason == "time":
        require(j - i == age, "TIME_HORIZON")
    if kind == "base":
        require(("impact" in row) == (n == 2) and len(positions) == len(row["trace"]), "BASE_FIELDS")
        if n == 2:
            require(len(row["impact"]) == 4 and min(row["impact"]) >= 0, "IMPACT")
        running = 0
        for offset, (mark, trace) in enumerate(zip(positions, row["trace"], strict=True)):
            tlo, low, thi, high, finish = trace
            running += sum(mark)
            require(
                low <= running <= high and row["start"] <= min(tlo, thi) <= max(tlo, thi) <= finish <= row["end"],
                "TRACE_RANGE",
            )
            require(all({tlo, thi, finish} <= trading_times(p, i + offset) for p in products), "TRACE_CLOCK")
        require(row["trace"][-1][-1] == row["end"], "TRACE_END")
    return reason


def check_day(i, p, row, out):
    require(row["day"] == DAYS[i], "ORDERED_DECISIONS")
    if p not in row["markets"]:
        return
    d = DAYS[i]
    require(
        i >= 62
        and i not in LAST
        and prior.lots(p, DAYS[i - 62])[0]
        and prior.lots(p, d)[0] == prior.lots(p, DAYS[i - 1])[0],
        "BEFORE_WARMUP",
    )
    group = row["markets"][p]
    votes = group["signals"]
    ready = group["ready"]
    out["ready"] += 1
    out["curve_ready"] += int("T" in ready)
    out["pair_ready"] += int("P" in ready)
    require(ready in ("PTQ", "TQ", "PQ", "Q") and ("P" in ready) == (PEERS[p][0] in row["markets"]), "JOINT_DAY")
    require(
        {k: v["side"] for k, v in votes.items() if k.startswith("Q")}
        == {k: v for k, v in squeeze(p, group["facts"]).items() if v},
        "SQUEEZE_DRIFT",
    )
    for key, e in votes.items():
        require(key in KEYS and key[0] in ready and e["side"] in (-1, 1), "DIRECTION")
        expected = deliveries(p, key, i)
        require((e["products"], e["months"]) == expected and all(e["months"]), "DELIVERY_MATCH")
        require(e["reserve"] > 0 and e["risk"] > 0 and sorted(e["paths"]) == sorted(VARIANTS), "ORDER_PLAN")
        out[key] += 1
        for case, v in e["paths"].items():
            length = DESIGN[key][2]
            age = {"shorter": length * 3 // 4, "longer": length * 5 // 4}.get(case, length)
            status = check_result(v, case, i, age, *expected)
            out[case + "_" + status] += 1
            out["projections"] += 1


def audit(archive, facts, pace=None):
    summary = {}
    for p in PRODUCTS:
        counts = Counter()
        for i, row in enumerate(archive):
            check_day(i, p, row, counts)
        source = facts[p]
        require(all(counts[k] == source.get(k, 0) for k in (*KEYS, "ready", "pair_ready", "curve_ready")), "INVENTORY")
        require(counts["projections"] == len(VARIANTS) * sum(counts[key] for key in KEYS), "MISSING_PROJECTION")
        summary[p] = counts
        if pace:
            pace.pace()
    return summary


def census():
    """Compare against the earlier 5m and native 15m collections without source access."""
    five = read(SPECIAL / "subbar-collection.json")["batches"]
    fifteen = read(SPECIAL / "collection.json")["windows"]
    with (MEDIUM / "rolls.csv").open(encoding="utf-8-sig") as stream:
        rolls = list(csv.DictReader(stream))
    labels_by_date = prior.dates()[1]
    fresh = {p: Counter() for p in PRODUCTS}
    require(len(five) == len(windows()), "BATCH_REFERENCE")
    for n, (lo, hi, _, _) in enumerate(windows()):
        earlier = five[n]
        source = read(part(DEST, n))
        require((earlier["first"], earlier["last"]) == (DAYS[lo], DAYS[hi - 1]), "REFERENCE_DATES")
        for p in PRODUCTS:
            facts = source["coverage"][p]
            fresh[p].update(facts)
            for leg in ("main", "later"):
                require(facts[leg + "_5m"] == earlier["counts"][p][leg + "5"], "REFERENCE_FIVE")
    for p in PRODUCTS:
        hist = sum((Counter(r["coverage"][p]) for r in fifteen), Counter())
        for leg in ("main", "later"):
            for k in ("_bars", "_days", "_empty"):
                require(hist[leg + k] == fresh[p][leg + k], "REFERENCE_FIFTEEN")
        series = list(labels_by_date[p].items())
        dates = [(b, old[0], new[0]) for (_, old), (b, new) in zip(series, series[1:]) if old[0] != new[0]]
        require(
            dates == [(r["交易日"], r["原交割月"], r["新交割月"]) for r in rolls if r["代码"] == p], "REFERENCE_ROLLS"
        )
    return dict(
        batch_leg_counts=len(five) * len(PRODUCTS) * 2, native_day_bar_empty=6 * len(PRODUCTS), roll_dates=len(rolls)
    )


def run(check=False):
    data = assemble(True)
    publish(HERE / "cross-check.json", census(), check)
    facts = read(HERE / "collection.json")["coverage"]
    stats = audit(data, facts, src.Pacer())
    publish(HERE / "projection-check.json", stats, check)
    print(sum(v["projections"] for v in stats.values()), "marked paths and explicit no-fills")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
