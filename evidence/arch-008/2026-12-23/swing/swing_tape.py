"""Assemble local research receipts. Independent checks for calendar, roll, margin and case coverage."""

from __future__ import annotations
import argparse
from collections import Counter
from datetime import date
from functools import lru_cache

from native import batches
from swing_base import HERE, WORK, PRODUCTS, WARMUP, HOLDS, dates, grid, costs, src, publish, read, require
from swing_book import decode
from swing_paths import Result, file, event_id, duration
from swing_rules import RULES, cross


def destination(p):
    return HERE / "tapes" / (p + ".json.gz")


@lru_cache(maxsize=4096)
def labels(d, n, prior):
    today = src.minute_id(date.fromisoformat(d))
    night = (n - 225) // 15
    origin = src.minute_id(date.fromisoformat(prior), 21) if prior and night else today
    return tuple(
        [origin + 15 * j for j in range(night)]
        + [today + i for i in range(540, 900, 15) if not (615 <= i < 630 or 690 <= i < 810)]
    )


def verify_leg(p, rows, i, name, side, case, result):
    if isinstance(result, str):
        require(result in ("empty", "band"), "MISSING_MARK")
        return result
    x = Result(*result)
    j = i + len(x.marks) - 1
    require(i <= j < len(rows) and j - i <= duration(name, case), "DATES_OUTSIDE")
    a = rows[i]
    b = rows[j]
    contract = a.symbol
    require(a.year == b.year and all(rows[k].symbol == contract for k in range(i, j)), "MONTH_JUMP")
    require(x.reason in ("target", "stop", "roll", "time", "cut"), "EXIT_CODE")
    if x.reason == "time":
        require(j - i == duration(name, case) and b.symbol == contract, "WRONG_HOLD")
    if x.reason == "cut":
        require((j + 1 == len(rows) or rows[j + 1].year != b.year) and x.end_minute % 1440 == 885, "WRONG_CUT")
    if x.reason == "target":
        require(HOLDS[name][-1] > 0 and sum(x.marks) > 0, "WRONG_TARGET")
    if x.reason == "roll":
        require(b.symbol != contract, "EXIT_OF_WRONG_MONTH")
    if b.symbol != contract:
        require(x.reason in ("roll", "stop", "target"), "ROLL_GAP")
    require(x.gap == 0 or x.reason == "stop", "GAP_TAG")
    require(x.tie == 0 or x.reason == "stop", "TIE")
    require(min(x.marks + [0]) <= 0 and x.worst <= min(0, sum(x.marks)), "MAE")
    require(x.bars > 0 and min(x.margin, x.in_tick, x.out_tick) > 0, "MARKS")
    require(x.start_minute <= x.end_minute and x.moves <= j - i, "SESSION_COUNT")
    fee = costs(p)[0]
    expected = dates()[1][p]
    first = labels(a.date, expected[a.date][1], rows[i - 1].date)
    last = labels(b.date, expected[b.date][1], rows[j - 1].date)
    require(x.start_minute == first[int(case == "delay")] and x.end_minute in last, "BAR_TIME")
    require((x.in_tick, x.out_tick) == (grid(p, a.date) * fee.mult, grid(p, b.date) * fee.mult), "STEP_CHANGE")
    require(all(v % (fee.mult * min(grid(p, a.date), grid(p, b.date))) == 0 for v in x.marks), "CASH_GRID")
    # Commission movement must agree with buy/sell slippage even at a step-size change.
    require((x.opening2 - x.opening) * side >= 0 and (x.closing2 - x.closing) * side <= 0, "SIDED_FEES")
    if j > i:
        require(x.end_minute > first[-1], "OLD_EXIT")
    if not x.gap:
        stress = (x.opening2 + x.closing2) * costs(p)[2] + 2 * (x.in_tick + x.out_tick) - sum(x.marks)
        require(stress <= a.checks[name][0], "PRETRADE_BOUND")
    return x.reason


def read_product(p, records=None):
    raw = records if records is not None else read(destination(p))
    rows = [decode(p, r) for r in raw]
    require([(r.date, r.symbol) for r in rows] == [(d, key[0]) for d, key in dates()[1][p].items()], "CALENDAR_CHANGED")
    return rows


def verify_product(p, records):
    rows = read_product(p, records)
    stats = Counter()
    tick = 0
    for i, r in enumerate(rows):
        stats["days"] += 1
        stats["minutes"] += dates()[1][p][r.date][1]
        step = grid(p, r.date)
        stats["step_changes"] += int(i > 0 and step != tick)
        tick = step
        change = bool(i and rows[i - 1].symbol != r.symbol)
        stats["rolls"] += int(change)
        if i < WARMUP or change or i == len(rows) - 1 or rows[i + 1].year != r.year:
            require(not r.ready, "FORBIDDEN_SIGNAL")
        if not r.ready:
            require(not r.side and not r.checks and not r.paths, "UNDECLARED_OUTCOME")
            continue
        stats["features"] += 1
        stats["votes"] += len(r.side)
        require(set(r.checks) == set(HOLDS) and all(min(v) > 0 for v in r.checks.values()), "MISSING_RESERVE")
        required = {(h, d, "base") for h in HOLDS for d in (1, -1)}
        required.update((RULES[k][0], v, case) for k, v in r.side.items() for case in ("delay", "shorter", "longer"))
        require(set(r.paths) == {event_id(*key) for key in required}, "TRADE_COVERAGE")
        for key in required:
            stats["paths"] += 1
            exit_code = verify_leg(p, rows, i, *key, r.paths[event_id(*key)])
            stats[exit_code] += 1
    return dict(stats)


def cross_checks(records):
    mapped = {p: {r[0]: r[2] for r in seq if r[2]} for p, seq in records.items()}
    for day in dates()[0]:
        given = {p: t[day] for p, t in mapped.items() if day in t}
        snap = {p: f.copy() for p, f in given.items()}
        cross(snap)
        require(snap == given, "UNIVERSE_SHIFT")


def verify(records):
    stats = {p: verify_product(p, records[p]) for p in PRODUCTS}
    cross_checks(records)
    total = Counter()
    for rec in stats.values():
        total.update(rec)
    require((total["days"], total["minutes"], total["rolls"]) == (14455, 5234835, 275), "EXPECTED_UNIVERSE")
    require(total["step_changes"] == 1 and stats["DCE.y"]["step_changes"] == 1, "STEP_DATE")
    return dict(products=stats, total=dict(total))


def gather_summary():
    from gather import lineage

    folder = WORK / "batches"
    require(read(folder / "source.json") == lineage(), "REBUILD_SOURCE")
    raw = {p: [] for p in PRODUCTS}
    provenance = []
    counts = Counter()
    for i, _ in enumerate(batches()):
        rec = read(folder / f"{i:03}.run.json")
        data = read(file(i))
        require(rec["coverage"] == data["coverage"], "COUNTS")
        for p in PRODUCTS:
            raw[p].extend(data["records"][p])
        counts.update(rec["coverage"])
        provenance.append(rec)
    proof = verify(raw)
    require(counts["days"] == counts["daily"] == 14455 and counts["bars"] * 15 == 5234835, "NATIVE_COVERAGE")
    require(counts["unequal"] == 0 and counts["features"] == proof["total"]["features"], "NATIVE_CHECK")
    for p in PRODUCTS:
        publish(destination(p), raw[p])
    publish(HERE / "scope.json", dict(projections=proof, source=dict(counts), batches=provenance))
    return proof


def confirm():
    manifest = read(HERE / "scope.json")
    result = verify({p: read(destination(p)) for p in PRODUCTS})
    require(result == manifest["projections"], "REPLAY_MISMATCH")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--assemble", action="store_true")
    args = parser.parse_args()
    print((gather_summary() if args.assemble else confirm())["total"])
