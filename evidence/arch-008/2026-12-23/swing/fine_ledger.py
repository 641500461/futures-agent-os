"""Second execution reconstruction from native 5-minute candles. The direction is a fixed input."""

from __future__ import annotations
from typing import NamedTuple
from swing_base import HOLDS, costs, grid, require
from swing_paths import Result


class Protection(NamedTuple):
    ref: int
    distance: int
    step: int
    cap: int
    band: int
    budget: int
    funding: int


def thresholds(p, date, history, horizon):
    """Recompute monetary protection from the 15 daily observations strictly before entry."""
    require(len(history) == 15, "FINE_HISTORY")
    total = 0
    for prev, row in zip(history, history[1:]):
        high, low = row[3:5]
        total += max(high - low, abs(prev[5] - low), abs(prev[5] - high))
    ref = history[-1][5]
    step = grid(p, date)
    _, initial, trail, goal = HOLDS[horizon]
    span = 1400 * step
    ticks = [(k * total + span - 1) // span for k in (initial, trail, goal)]
    first = max(4, ticks[0]) * step
    follow = max(first, ticks[1] * step)
    target = max(first + step, ticks[2] * step) if goal else 0
    band = max(1, total * 75 // span) * step
    upper = ref + band + step * 2
    economics, rate, shock = costs(p)
    opening = economics.fee(upper, economics.start)
    closing = max(economics.fee(upper + first, actual) for actual in [economics.today, economics.old])
    budget = shock * (opening + closing) + economics.mult * (first + 4 * step)
    funding = (upper * economics.mult * rate + 9999) // 10000 + shock * opening
    return Protection(ref, first, follow, target, band, budget, funding)


def aggregate(three):
    require(len(three) == 3 and [b[0] - three[0][0] for b in three] == [0, 5, 10], "TRIO_CLOCK")
    valid = [b for b in three if b[6] > 0]
    if not valid:
        # A no-trade quarter on the old delivery is ignored by both execution clocks.
        return (three[0][0], 0, *([three[-1][5]] * 4), 0, three[-1][7])
    return (
        three[0][0],
        0,
        valid[0][2],
        max(b[3] for b in valid),
        min(b[4] for b in valid),
        valid[-1][5],
        sum(b[6] for b in valid),
        three[-1][7],
    )


def settlement(p, dates, i, j, entry, exit_px, direction):
    """Price each leg separately. Reuse the fee tariff, not primary path cost logic."""
    fee = costs(p)[0]
    a, b = grid(p, dates[i]), grid(p, dates[j])
    charges = []
    for units in (1, 2):
        x, z = entry + units * direction * a, exit_px - units * direction * b
        quote = fee.fee(z, fee.old)
        if i == j:
            quote = max(quote, fee.fee(z, fee.today))
        charges.extend((fee.fee(x, fee.start), quote))
    return (*charges, a * fee.mult, b * fee.mult)


def touch(low, high, start, stop, target, clock):
    """Use signed prices so a short trades on the same axis as a long."""
    if start <= stop:
        return start, "stop", int(start < stop), 0
    if target is not None and start >= target:
        return target, "target", 0, 0
    if clock:
        return start, clock, 0, 0
    profit = target is not None and high >= target
    if low <= stop:
        return stop, "stop", 0, int(profit)
    if profit:
        return target, "target", 0, 0
    return None


def reconstruct(p, dates, begin, end, month, active, series, rule, horizon, side, scenario, fine):
    """A separate signed-price event traversal. series[date index, month] is a bounded in-memory view."""
    n = HOLDS[horizon][0]
    age = n * {"shorter": 3, "longer": 5}.get(scenario, 4) // 4
    bar_start = (3 if fine else 1) if scenario == "delay" else 0
    start = series[begin, month]
    candidate = start[bar_start : bar_start + (3 if fine else 1)]
    opening = next((u for u in candidate if u[6]), None)
    if opening is None:
        return "empty"
    if abs(opening[2] - rule.ref) > rule.band:
        return "band"
    basis = opening[2] * side
    previous = basis
    stop = basis - rule.distance
    take = basis + rule.cap if rule.cap else None
    nav = []
    tightened = bars = 0
    amount, rate, _ = costs(p)
    peak = opening[2]
    adverse = 0
    for j in range(begin, min(end, begin + age) + 1):
        reason = "roll" if active[j] != month else "time" if j == begin + age else ""
        remaining = series[j, month]
        mark = None
        for b in remaining[bar_start if j == begin else 0 :]:
            timestamp, _, op, high, low, last, volume, _ = b
            if not volume:
                continue
            bars += 1
            left, right = (low, high) if side == 1 else (-high, -low)
            signed = side * op
            due = reason or ("cut" if j == end and 885 <= timestamp % 1440 < 900 else "")
            trigger = touch(left, right, signed, stop, take, due)
            if trigger:
                out, code, gap, both = trigger
                nav.append((out - previous) * amount.mult)
                peak = max(peak, out * side)
                adverse = min(adverse, out - basis)
                if code == "target" and signed < out:
                    adverse = min(adverse, left - basis)
                light = any(z[6] < 5 or z[3] == z[4] for z in (opening, b))
                return Result(
                    code,
                    opening[0],
                    timestamp,
                    *settlement(p, dates, begin, j, opening[2], side * out, side),
                    (peak * amount.mult * rate + 9999) // 10000,
                    adverse * amount.mult,
                    gap,
                    int(light),
                    both,
                    tightened,
                    bars,
                    nav,
                )
            mark = side * last
            peak = max(peak, high)
            adverse = min(adverse, left - basis)
        require(mark is not None and not reason, "FINE_NO_MARK")
        nav.append((mark - previous) * amount.mult)
        previous = mark
        if mark > stop + rule.step:
            stop = mark - rule.step
            tightened += 1
    raise ValueError("FINE_NO_CLOSE")


def difference(coarse, fine):
    """Only economic and risk differences are inputs to the account sensitivity run."""
    if isinstance(coarse, str):
        require(coarse == fine, "ENTRY_CHANGE")
        return {}
    require(isinstance(fine, Result), "MISSING_FINE_OUTCOME")
    require(len(coarse.marks) == len(fine.marks), "FINE_EXIT_SESSION")
    require(
        all(
            0 <= u - v < 15 and (u - v) % 5 == 0
            for u, v in ((fine.start_minute, coarse.start_minute), (fine.end_minute, coarse.end_minute))
        ),
        "FINE_QUARTER",
    )
    require(coarse.marks[:-1] == fine.marks[:-1] and coarse.moves == fine.moves, "FINE_MARK")
    # Timestamps, duration (in bars), maximum intraday excursion and margin proxy have different resolutions.
    # Store monetary movements and risk-relevant flag changes, excluding absolute market levels.
    keys = (
        "reason",
        "opening",
        "closing",
        "opening2",
        "closing2",
        "in_tick",
        "out_tick",
        "margin",
        "gap",
        "thin",
        "tie",
        "marks",
    )
    return {k: getattr(fine, k) for k in keys if getattr(coarse, k) != getattr(fine, k)}
