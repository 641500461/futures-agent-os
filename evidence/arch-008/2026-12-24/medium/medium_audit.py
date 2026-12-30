"""Offline certification of exchange-day alignment and all counterfactual matching receipts."""

from __future__ import annotations
from collections import Counter
import argparse
import csv
from functools import lru_cache
import sys
from medium_source import (
    HERE,
    PREV,
    DAYS,
    WEEK,
    PRODUCTS,
    LABELS,
    YEARS,
    LAST,
    INDEX,
    STOPS,
    WARM,
    start,
    features,
    span,
    month,
    costs,
    grid,
    publish,
    require,
    variants,
)
from medium_data import records, archive
from swing_tape import labels
from swing_paths import Result

sys.path.insert(0, str(PREV / "session-study"))
from session_reconcile import tariff  # noqa: E402


@lru_cache(maxsize=5000)
def clock(day, length, prev, coarse):
    stamps = labels(day, length, prev)
    return stamps if coarse else tuple(t + gap for t in stamps for gap in (0, 5, 10))


def times(p, i, coarse):
    d = DAYS[i]
    return clock(d, LABELS[p][d][1], DAYS[i - 1] if i else None, coarse)


def verify(p, i, s, risk, reserve, side, variant, r):
    if isinstance(r, str):
        require(r in ("empty", "band"), "UNRESOLVED")
        return r
    b = Result(*r)
    duration = span(variant)
    j = i + len(b.marks) - 1
    require(i <= j <= i + duration and j < len(DAYS) and DAYS[j][:4] == DAYS[i][:4], "TERM")
    require(s == month(p, i) == month(p, i - 1) and all(month(p, k) == s for k in range(i, j)), "ROLL_OVER")
    require(b.reason in ("stop", "cut", "time", "roll") and b.start_minute <= b.end_minute and b.bars > 0, "PATH")
    require(b.gap in (0, 1) and b.thin in (0, 1) and not b.tie and 0 <= b.moves <= j - i, "FLAGS")
    if month(p, j) != s:
        require(b.reason in ("roll", "stop"), "ROLL_OUT")
    if b.reason == "roll":
        require(month(p, j) != s, "EARLY_ROLL")
    if b.reason == "cut":
        require(j in LAST.values() and 885 <= b.end_minute % 1440 < 900, "CUT")
    if b.reason == "time":
        require(j - i == duration, "AGE")
    coarse = variant.startswith("coarse")
    first = times(p, i, coarse)
    offset = 3 if variant.startswith("late") else 0
    require(b.start_minute in first[offset : offset + (1 if coarse else 3)], "ENTRY_TIME")
    require(b.end_minute in times(p, j, coarse), "EXIT_TIME")
    require(b.start_minute > times(p, i - 1, False)[-1], "CUTOFF")
    require(b.gap == 0 or b.reason == "stop", "GAP")
    contract, _, scale = costs(p)
    require(
        all(isinstance(v, int) and v % (contract.mult * grid(p, DAYS[i + n])) == 0 for n, v in enumerate(b.marks)),
        "MARK_GRID",
    )
    fees = (b.opening, b.closing, b.opening2, b.closing2, b.in_tick, b.out_tick, scale)
    tariff(p, DAYS[i], DAYS[j], side, sum(b.marks), fees)
    require(b.margin > 0 and reserve > 0 and risk > 0 and b.worst <= 0, "RISK")
    stress = scale * (b.opening2 + b.closing2) + 2 * (b.in_tick + b.out_tick)
    require(b.gap or stress - sum(b.marks) <= risk, "BUDGET_BOUND")
    return b.reason


def expectations():
    with (PREV / "session-study" / "coverage.csv").open(encoding="utf-8-sig", newline="") as f:
        return {(r["代码"], int(r["年份"])): r for r in csv.DictReader(f)}


def check_year(y):
    calendar = expectations()
    batch = records(y)
    prior = features()
    out = {}
    for p in PRODUCTS:
        known = calendar[p, y]
        expected = batch["coverage"][p]
        seq = batch["series"][p]
        require(
            len(seq) == int(known["交易日"]) == expected["days"]
            and expected["five"] == int(known["5分钟根数"]) == int(known["15分钟根数"]) * 3,
            "SIZE",
        )
        wanted = [d for i, d in enumerate(DAYS) if int(d[:4]) == y and i >= start(p)]
        require([r[0] for r in seq] == wanted, "SEQUENCE")
        c = Counter(five=expected["five"], days=len(wanted), zero=expected.get("zero", 0))
        for day, s, ppm, checks, paths in seq:
            i = INDEX[day]
            require(month(p, i) == s and (ppm is None if i == start(p) else isinstance(ppm, int)), "DATED")
            if i > start(p) and month(p, i - 1) != s:
                c["rolls"] += 1
            if i < start(p) + WARM or i not in prior[p]:
                require(not checks and not paths, "EARLY")
                c["warm" if i < start(p) + WARM else "skip"] += 1
                continue
            require(len(checks) == 2 and checks[0][1] == checks[1][1] and i not in LAST.values(), "PRETRADE")
            c["ready"] += 1
            c["weekly"] += int(WEEK[i])
            require(len(paths) == 4 * len(variants(i)), "COUNT")
            for stop, (risk, reserve) in zip(STOPS, checks, strict=True):
                for side, label in ((1, "+"), (-1, "-")):
                    prefix = stop[0] + label
                    for k in variants(i):
                        r = paths[prefix + k]
                        reason = verify(p, i, s, risk, reserve, side, k, r)
                        c[reason] += 1
                        c["paths"] += 1
                        if k in ("coarse", "coarse_fast"):
                            other = paths[prefix + ("main" if k == "coarse" else "fast")]
                            c["paired"] += 1
                            if isinstance(r, str) or isinstance(other, str):
                                require(r == other, "RESOLUTION_ENTRY")
                            else:
                                z, w = Result(*r), Result(*other)
                                c["economic_change"] += int(
                                    (z.marks, z.opening, z.closing) != (w.marks, w.opening, w.closing)
                                )
                                c["gap_change"] += int(z.gap != w.gap)
        require(
            c["rolls"] == int(known["换月数"])
            and c["paths"] == expected["paths"]
            and c["ready"] * 2 == expected["reference"]
            and c["ready"] == expected["ready"],
            "AUDIT_TOTALS",
        )
        out[p] = dict(c)
    return out


def audit(years=YEARS, check=False):
    data = {str(y): check_year(y) for y in years}
    counts = sum((Counter(v) for e in data.values() for v in e.values()), Counter())
    if tuple(years) == YEARS:
        require(
            (counts["days"], counts["five"], counts["rolls"], counts["warm"]) == (14455, 1046967, 275, 1260), "COVERAGE"
        )
        publish(HERE / "coverage.json", dict(years=data, all=dict(counts)), check)
    print("audit", tuple(years), dict(counts), flush=True)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    cmd = arg.add_mutually_exclusive_group(required=True)
    cmd.add_argument("--check", action="store_true")
    cmd.add_argument("--assemble", action="store_true")
    cmd.add_argument("--year", type=int, choices=YEARS)
    args = arg.parse_args()
    if args.assemble:
        archive()
    audit((args.year,) if args.year else YEARS, args.check)
