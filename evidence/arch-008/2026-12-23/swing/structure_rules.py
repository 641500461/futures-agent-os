"""Follow-up only. Finished intraday patterns on a daily and weekly backdrop. No price data are saved."""

from __future__ import annotations
from collections import Counter
from statistics import median
from typing import NamedTuple
from swing_base import costs, grid, ceil, require, lots
from swing_paths import Result, charges

CLOCKS = (600, 675, 870)
RULES = {"crossing": "顺势放量突破", "reclaim": "区间扫出后收回", "resumption": "顺势反包"}
VARIANTS = ("base", "delay", "shorter", "longer", "reverse", "flat")
SLOTS = list(range(540, 615, 5)) + list(range(630, 690, 5)) + list(range(810, 900, 5))


class Setup(NamedTuple):
    side: int
    close: int
    edge: int
    last_range: int


class Limits(NamedTuple):
    band: int
    distance: int
    risk: int
    margin: int


def pattern(previous, rows, clock):
    require(
        len(rows) == 12 and [x[0] % 1440 for x in rows] == [n for n in SLOTS if n < clock][-12:], "SETUP_PREVIOUS_HOUR"
    )
    if min(b[6] for b in rows) <= 0:
        return {}
    end, prev = rows[-1], rows[-2]
    c = end[5]
    hi, low = max(r[3] for r in rows[-3:]), min(r[4] for r in rows[-3:])
    before_hi, before_low = max(b[3] for b in rows[:-3]), min(b[4] for b in rows[:-3])
    width = end[3] - end[4]
    out = {}
    for side in (1, -1):
        if side * (c - end[2]) <= 0:
            continue
        left = 4 if side == 1 else 3
        right = 3 if side == 1 else 4
        weekly = side * previous["weekly"] > 0
        daily = side * previous["d20"] > 0
        old_edge = max(side * z[right] for z in rows[:-1])
        if (
            weekly
            and daily
            and side * c > old_edge
            and side * (c - rows[-3][2]) > 0
            and end[6] > median(b[6] for b in rows[:-1])
        ):
            out["crossing"] = Setup(side, c, end[left], width)
        down = low < before_low
        up = hi > before_hi
        reversal = down and not up if side == 1 else up and not down
        if reversal and before_low < c < before_hi and side * (2 * c - hi - low) > 0 and (weekly or daily):
            out["reclaim"] = Setup(side, c, low if side == 1 else hi, width)
        if (
            weekly
            and side * previous["slow"] > 0
            and side * (c - rows[0][2]) > 0
            and side * (prev[5] - prev[2]) < 0
            and side * (c - prev[right]) > 0
        ):
            out["resumption"] = Setup(side, c, min(side * prev[left], side * end[left]) * side, width)
    return out


def limits(p, day, signal):
    tick = grid(p, day)
    fee, rate, shock = costs(p)
    d, ref, edge, width = signal
    require(
        d in (1, -1) and (ref - edge) * d > 0 and width > 0 and not (width % tick or ref % tick or edge % tick),
        "STRUCT_GRID",
    )
    band = max(tick, ceil(width, 4 * tick) * tick)
    distance = max((ref - edge) * d + tick, band + 4 * tick)
    require(ref - distance > tick * 2, "STRUCT_RANGE")
    opening = ref + band + tick * 2
    closing = ref + distance + tick * 2
    a = fee.fee(opening, fee.start)
    b = max(fee.fee(closing, k) for k in [fee.old, fee.today])
    risk = (distance + band + tick * 4) * fee.mult + (a + b) * shock
    margin = ceil(opening * rate * fee.mult, 10000) + a * shock
    return Limits(band, distance, risk, margin)


def trajectory(p, dates, i, end, month, series, clock, setup, pricing, variant, active=lots):
    """An entry is eligible only on its quoted open. No hold through a main contract change."""
    require(variant in VARIANTS and i < end and clock in CLOCKS, "STRUCT_FLAVOR")
    age = {"shorter": 3, "longer": 7}.get(variant, 5)
    side = setup.side * (-1 if variant == "reverse" else 1)
    unit = grid(p, dates[i])
    fee, rate, shock = costs(p)
    opening = clock + (10 if variant == "delay" else 5)
    bars = series[i, month]
    entry = bars[-len(SLOTS) + SLOTS.index(opening)]
    require(entry[0] % 1440 == opening, "STRUCT_ENTRY_CLOCK")
    if not entry[6]:
        return "empty"
    price = entry[2]
    if abs(price - setup.close) > pricing.band:
        return "band"
    stop = setup.close - side * pricing.distance
    require(side * (price - stop) >= 4 * unit, "STRUCT_WRONG_EDGE")
    peak = mark = price
    count = moves = worst = 0
    marks = []
    for j in range(i, min(i + age, end) + 1):
        day = dates[j]
        tick = grid(p, day)
        require(not stop % tick, "STRUCT_EXIT_GRID")
        rows = series[j, month]
        due = "roll" if active(p, day)[0] != month else "time" if j == i + age else ""
        close = None
        for b in rows:
            if (j == i and b[0] < entry[0]) or not b[6]:
                continue
            count += 1
            op, hi, lo, cl = b[2:6]
            exit_by = due or (
                "cut" if (j == end and 885 <= b[0] % 1440 < 900) or (variant == "flat" and b[0] % 1440 == 895) else None
            )
            hurt = lo if side == 1 else hi
            skip = 0
            if side * (op - stop) <= 0:
                out, why = op, "stop"
                skip = int(stop != op)
            elif exit_by:
                out, why = op, exit_by
            elif side * (hurt - stop) <= 0:
                out, why = stop, "stop"
            else:
                worst = min(worst, side * (hurt - price))
                peak = max(peak, hi)
                close = cl
                continue
            marks.append((out - mark) * side * fee.mult)
            amt = charges(p, side, price, out, unit, tick, j == i)
            worst = min(worst, side * (out - price))
            peak = max(peak, out)
            thin = int(any(k[6] < 5 or k[3] == k[4] for k in (entry, b)))
            require(sum(marks) == (out - price) * side * fee.mult and (variant != "flat" or j == i), "STRUCT_MARK")
            worst_loss = (amt[2] + amt[3]) * shock + 2 * (unit + tick) * fee.mult - sum(marks)
            require(skip or worst_loss <= pricing.risk, "STRUCT_BOUND")
            return Result(
                why,
                entry[0],
                b[0],
                *amt,
                unit * fee.mult,
                tick * fee.mult,
                ceil(peak * rate * fee.mult, 10000),
                worst * fee.mult,
                skip,
                thin,
                0,
                moves,
                count,
                marks,
            )
        require(close is not None and not due and j < end and variant != "flat", "STRUCT_UNRESOLVED")
        marks.append((close - mark) * side * fee.mult)
        mark = close
        final = [v for v in rows[-12:] if v[6]]
        require(len(rows) >= 12 and rows[-12][0] % 1440 == 840 and rows[-1][0] % 1440 == 895, "STRUCT_DAY_END")
        # A thin final hour cannot move the stop. The prior stop stays in force overnight.
        if len(final) == 12:
            floor = min(x[4] if side == 1 else -x[3] for x in final) - tick
            if floor > side * stop:
                stop = side * floor
                moves += 1
        require(side * (close - stop) > 0, "STRUCT_TRAIL")
    raise ValueError("STRUCT_NO_EXIT")


def extract(p, days, prior, series, pace):
    end = max(prior)
    stats = Counter()
    receipts = []
    for i, features in sorted(prior.items()):
        day = days[i]
        s = lots(p, day)[0]
        setups = []
        if features:
            rows = series[i, s][-len(SLOTS) :]
            require([t[0] % 1440 for t in rows] == SLOTS, "STRUCT_SLOTS")
            for clock in CLOCKS:
                past = SLOTS.index(clock)
                signals = pattern(features, rows[past - 12 : past], clock)
                stats["windows"] += 1
                for key, sig in signals.items():
                    terms = limits(p, day, sig)
                    stats["setups"] += 1
                    # Keep the ineligible risk to explain non-fills. Never simulate an over-budget entry.
                    cases = {}
                    if terms.risk <= 100000:
                        stats["within"] += 1
                        for case in VARIANTS:
                            target = trajectory(p, days, i, end, s, series, clock, sig, terms, case)
                            cases[case] = target
                            stats[target if isinstance(target, str) else target.reason] += 1
                    setups.append([clock, key, sig.side, terms.risk, terms.margin, cases])
        receipts.append([day, s, bool(features), setups])
        if i % 8 == 0:
            pace.pace()
    return receipts, dict(stats)
