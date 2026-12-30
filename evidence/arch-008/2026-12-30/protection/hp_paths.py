"""Price the new copper and PP variants from the executable K-line tape. Standard exits use the frozen module."""

from __future__ import annotations

from datetime import date

from hp_rules import CU, PP, require
from protect_paths import initial, action_at, market, prior, settlement
from solo_paths import setup  # noqa:F401
from reg_paths import price as standard


def half_lock(stop, origin, favorable, distance, tick):
    profit = favorable - origin
    return stop if profit < distance else max(stop, origin + profit // (2 * tick) * tick)


def end_stop(mode, stop, origin, best, close, distance, tick, atr5=0):
    """Only closed marks can ratchet the stop, which cannot be loosened by a later expansion."""
    amount = 2 * distance
    if mode == "atr":
        require(atr5 > 0 and atr5 % tick == 0, "ATR5")
        amount = min(3 * distance, max(distance, atr5))
    if mode == "tight" and best - origin >= 2 * distance:
        amount = distance
    stop = max(stop, best - amount)
    if close - origin >= distance:
        stop = max(stop, origin)
    if mode == "half_day":
        stop = half_lock(stop, origin, best, distance, tick)
    return stop


def completed_atr(x, p, s, j, tick, last):
    history = [x.daily[p, s][market.minute(d)] for d in x.days[j - 5 : j + 1]]
    require(len(history) == 6 and history[-1][5] == last and min(row[6] for row in history) > 0, "ATR_DATES")
    tr = sum(max(a[5], b[3]) - min(a[5], b[4]) for a, b in zip(history[:-1], history[1:], strict=True))
    return prior.ceil(tr, 5 * tick) * tick


def friday_instruction(mode, profit, r):
    """Relative to the current civil Friday. Night clocks survive exchange-date rollover."""
    if mode == "weak":
        return 885 if profit < r else 0
    if mode == "strong":
        return 885 if profit >= r else 0
    return {"friday": 885, "n21": 1260, "n22": 1320, "n00": 1485, "none": 0, "night_weak": 0}[mode]


def trajectory(x, tape, i, k, kind, age, when, *, close_at, quarter=False, trace=False, penetrate=False, record=None):
    (p,), (s,), (side,) = k.products, k.symbols, k.dirs
    first = market.minute(x.days[i], when)

    def bars(j):
        if quarter:
            return [v for v in x.bars.get((j, p, s), ()) if v[6] > 0]
        return tape.get((j, p, s), {}).values()

    opening = next((v for v in bars(i) if v[0] == first), None)
    if not opening:
        return "empty"
    op = opening[2]
    if abs(op - k.refs[0]) > k.bands[0]:
        return "band"
    fee, rate, shock = market.costs(p)
    multiplier = side * fee.mult
    peak = basis = op
    origin = water = side * op
    tick = market.grid(p, x.days[i])
    if p == CU:
        mode, rule = kind.split(".")
        require(mode in ("lock", "half_day", "half_q", "tight", "atr"), "TRAIL")
    else:
        require(p == PP and kind in ("protect", "daycap"), "ALTERNATIVE")
        mode, rule = "lock", "none"
    distance, gain = initial(side, k.refs[0], op, k.distance, tick, "cap" if p == PP else "lock")
    decisions = []
    updates = []
    timed = 0
    watch = 0
    duration = 15 if quarter else 5
    best_close = 0
    mark_time = 0
    stop = origin - distance
    goal = None if gain is None else origin + gain
    carry = []
    worst = 0
    marks = []
    readings = []
    already_hit = False
    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        start = market.minute(day)
        grid = market.grid(p, day)
        require(stop % grid == 0 and (goal is None or goal % grid == 0), "STOP_GRID")
        due = "roll" if x.primary(j, p) != s else "time" if j == i + age else "ratchet" if already_hit else ""
        last = None
        diary = []
        for row in bars(j):
            t = row[0]
            if t < first:
                continue
            require(row[6] > 0, "NO_VOLUME")
            if p == CU and not due and not timed and t == start + 870 and date.fromisoformat(day).weekday() == 4:
                require(last is not None and mark_time == t, "CLOSED_1430")
                mark = (last - op) * side
                offset = friday_instruction(rule, mark, distance)
                if offset:
                    timed = start + offset
                if rule == "night_weak":
                    watch = start + 1320
                if trace:
                    decisions.append([t, mark * fee.mult, timed, watch])
            if watch and t >= watch and not due:
                if t == watch:
                    require(mark_time == t and last is not None and day != x.days[i], "FRIDAY_2200")
                    profit = side * (last - basis)
                    if profit < 0:
                        timed = t + 15
                    if trace:
                        decisions.append([t, profit * fee.mult, timed, 0])
                watch = 0
            clock = due or (
                "cut"
                if j in x.final and t >= start + 885
                else ("calendar" if rule == "friday" else "review" if rule in ("weak", "strong") else "night")
                if timed and t >= timed
                else "day"
                if kind == "daycap" and t >= start + close_at
                else ""
            )
            low = side * row[4 if side > 0 else 3]
            high = side * row[3 if side > 0 else 4]
            if trace and last is None and j > i:
                # First executable open of the next exchange trading date, possibly night.
                carry.append([t, (row[2] - basis) * multiplier, (side * basis - stop) * fee.mult])
            action = action_at(low, high, row[2] * side, stop, goal, clock, grid if penetrate else 0)
            if action:
                signed, reason, gap, tie = action
                price = signed * side
            else:
                price = row[5]
            value = (price - op) * multiplier
            if trace:
                if not diary:
                    diary = [t, value, t, value, t]
                if value < diary[1]:
                    diary[:2] = [t, value]
                if value > diary[3]:
                    diary[2:4] = [t, value]
                diary[-1] = t
            if action:
                marks.append([(price - basis) * multiplier])
                require(len(marks) == j - i + 1 and sum(v[0] for v in marks) == value, "MARKS")
                out = dict(
                    start=first,
                    end=t,
                    through=day,
                    reason=reason,
                    marks=marks,
                    margin=prior.ceil(max(peak, price) * rate * fee.mult, 10000),
                    worst=min(worst, value),
                    gap=gap,
                    thin=int(any(v[6] < 5 or v[3] == v[4] for v in (opening, row))),
                    tie=tie,
                    costs=[[*settlement(p, x.days, i, j, op, price, side), shock]],
                )
                if trace:
                    out["trace"] = [*readings, diary]
                    out["carry"] = carry
                    out["r"] = distance * fee.mult
                    out["reward"] = None if gain is None else gain * fee.mult
                    require(len(carry) == j - i, "CARRY_DATES")
                    if record is not None:
                        record.update(
                            decisions=decisions,
                            updates=updates,
                            max_closed=best_close,
                            stop=(stop - origin) * fee.mult,
                            planned=timed,
                        )
                return out
            last = price
            mark_time = t + duration
            best_close = max(best_close, (side * last - origin) * fee.mult)
            if mode == "half_q" and mark_time % 15 == 0:
                before = stop
                stop = half_lock(stop, origin, side * last, distance, grid)
                if trace and before != stop:
                    updates.append(
                        [
                            mark_time,
                            "quarter",
                            (before - origin) * fee.mult,
                            (stop - origin) * fee.mult,
                            (side * last - origin) * fee.mult,
                            0,
                        ]
                    )
            peak = max(peak, row[3])
            worst = min(worst, (low - origin) * fee.mult)
        if last is None or due or j in x.final or j == i + age or kind == "daycap":
            return "unresolved"
        marks.append([(last - basis) * multiplier])
        basis = last
        water = max(water, side * basis)
        before = stop
        atr = completed_atr(x, p, s, j, grid, last) if mode == "atr" else 0
        stop = end_stop(mode, stop, origin, water, side * last, distance, grid, atr)
        # A tightening through the completed close is already triggered: it cannot be cancelled by a bounce.
        already_hit = stop >= side * last
        if trace:
            if before != stop:
                updates.append(
                    [
                        mark_time,
                        "end",
                        (before - origin) * fee.mult,
                        (stop - origin) * fee.mult,
                        (side * last - origin) * fee.mult,
                        atr * fee.mult,
                    ]
                )
            readings.append(diary)
    raise ValueError("SHORT_REPLAY")


def execute(x, tape, i, k, age, kind):
    if kind in ("hold", "failure", "cap"):
        return standard(x, tape, i, k, age, 630, kind), {}
    paths = {}
    log = {}
    variants = {
        "base": (630, age, 885),
        "delay": (645, age, 885),
        "plus5": (635, age, 885),
        "plus10": (640, age, 885),
        "shorter": (630, 3 * age // 4, 870),
        "longer": (630, 5 * age // 4, 890),
        "quarter": (630, age, 885),
        "reverse": (630, age, 885),
    }
    if k.products[0] == PP:
        variants["through"] = (630, age, 885)
    for case, (at, period, end) in variants.items():
        entry = k._replace(dirs=(-k.dirs[0],)) if case == "reverse" else k
        path = trajectory(
            x,
            tape,
            i,
            entry,
            kind,
            period,
            at,
            close_at=end,
            quarter=case == "quarter",
            trace=case == "base",
            penetrate=case == "through",
            record=log,
        )
        require(isinstance(path, dict) or path in ("empty", "band"), "UNRESOLVED")
        paths[case] = path
    return paths, log
