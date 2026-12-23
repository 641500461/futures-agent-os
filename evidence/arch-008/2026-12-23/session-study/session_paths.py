"""Build signed cash paths on native, non-empty five-minute opens. No chart-level future state in proposals."""

from __future__ import annotations
from typing import NamedTuple
from session_source import CLOCKS, GOALS, LIVES, prior, costs, grid, minute, require
from fine_ledger import settlement

VARIANTS = ("base", "delay", "shorter", "longer")
DAILY_EXIT = (890, 890, 885, 895)


class Limits(NamedTuple):
    ref: int
    distance: int
    tolerance: int
    risk: int
    margin: int


def limits(p, day, edge, side):
    ref, bottom, top = edge
    require(bottom <= ref <= top and side in (1, -1), "BAD_EDGE")
    tick = grid(p, day)
    gap = max(4 * tick, (ref - bottom if side == 1 else top - ref) + tick)
    tolerance = max(tick, prior.ceil(top - bottom, 3 * tick) * tick)
    fee, rate, shock = costs(p)
    worst = ref + tolerance + 2 * tick
    op = fee.fee(worst, fee.start)
    cl = max(fee.fee(worst + gap, k) for k in (fee.today, fee.old))
    risk = (gap + 4 * tick) * fee.mult + shock * (op + cl)
    reserve = prior.ceil(worst * fee.mult * rate, 10000) + shock * op
    return Limits(ref, gap, tolerance, risk, reserve)


def point(b, side, stop, level, scheduled):
    """A limit target must trade through. At an ambiguous OHLC, stop before target."""
    op = b[2] * side
    low, high = (b[4], b[3]) if side == 1 else (-b[3], -b[4])
    if op <= stop:
        return op, "stop", int(op < stop), 0
    if level is not None and op > level:
        return level, "target", 0, 0
    if scheduled:
        return op, scheduled, 0, 0
    win = level is not None and high > level
    if low <= stop:
        return stop, "stop", 0, int(win)
    if win:
        return level, "target", 0, 0
    return None


def path(x, raw, p, s, i, slot, side, k, intraday, variant):
    require(0 <= variant < 4 and (not intraday or slot != 2), "PATH_CASE")
    start = minute(x.days[i], CLOCKS[slot] + 5 + 15 * int(variant == 1))
    opening = next((b for b in raw[i, p, s] if b[0] == start), None)
    require(opening is not None, "ENTRY_MISSING")
    if not opening[6]:
        return "empty"
    entry = opening[2]
    if abs(entry - k.ref) > k.tolerance:
        return "band"
    horizon = 0 if intraday else LIVES[slot] * (4, 4, 3, 5)[variant] // 4
    goal = GOALS[slot]
    fee, rate, _ = costs(p)
    mult = fee.mult
    peak = entry
    signed = side * entry
    stop = signed - k.distance
    target = signed + goal * k.distance if goal else None
    water = signed
    mark = entry
    marks = []
    for j in range(i, min(i + horizon + 1, len(x.days))):
        day = x.days[j]
        rows = raw.get((j, p, s), ())
        scheduled = "roll" if x.primary(j, p) != s else None
        if not intraday and j == i + horizon:
            scheduled = scheduled or "time"
        end = minute(day, DAILY_EXIT[variant] if intraday else 885) if intraday or j in x.final else None
        close = None
        for b in rows:
            if b[0] < start or not b[6]:
                continue
            if end and b[0] >= end:
                scheduled = scheduled or ("flat" if intraday else "cut")
            result = point(b, side, stop, target, scheduled)
            if result:
                signed_exit, reason, gap, tie = result
                value = side * signed_exit
                marks.append(side * (value - mark) * mult)
                require(sum(marks) == side * (value - entry) * mult and len(marks) == j - i + 1, "TRADE_CASH")
                require(value % grid(p, day) == 0 and entry % grid(p, x.days[i]) == 0, "EXIT_GRID")
                charges = list(settlement(p, x.days, i, j, entry, value, side))
                margin = prior.ceil(max(peak, value, b[2]) * mult * rate, 10000)
                thin = int(any(v[6] < 5 or v[3] == v[4] for v in (opening, b)))
                return [start, b[0], reason, thin, gap, tie, margin, marks, charges]
            peak = max(peak, b[3])
            close = b[5]
        if close is None or scheduled or end:
            return "unresolved"
        marks.append(side * (close - mark) * mult)
        mark = close
        water = max(water, close * side)
        stop = max(stop, water - 2 * k.distance)
    raise ValueError("NO_END_WINDOW")


def matched(x, raw, p, s, i, slot, side, edge):
    k = limits(p, x.days[i], edge, side)
    # Each entry has an immutable set of scenarios. Store unique cash adjustments only.
    unique = []
    positions = []
    for intraday in (False, True) if slot < 2 else (False,):
        for v in range(4):
            a = path(x, raw, p, s, i, slot, side, k, intraday, v)
            if a not in unique:
                unique.append(a)
            positions.append(unique.index(a))
    return [k.risk, k.margin, positions, unique]


def outcome(record, index):
    return record[3][record[2][index]]


def unpack(p, days, i, record, index):
    obj = outcome(record, index)
    if isinstance(obj, str):
        require(obj in ("empty", "band", "unresolved"), "MISSING_PATH")
        return obj
    start, end, cause, thin, gap, tie, margin, marks, fees = obj
    return dict(
        start=start,
        end=end,
        reason=cause,
        thin=thin,
        gap=gap,
        tie=tie,
        margin=margin,
        through=days[i + len(marks) - 1],
        marks=[[v] for v in marks],
        costs=[[*fees, costs(p)[2]]],
    )
