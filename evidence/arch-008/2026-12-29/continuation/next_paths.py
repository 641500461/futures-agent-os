"""Single-leg replay with prespecified 14:30 copper decisions, prior-day gap and close-only trailing stops."""

from __future__ import annotations

from dataclasses import replace

from next_rules import SPECS, EXITS, SLOTS, require
from protect_paths import initial, action_at, market, prior, settlement
from solo_paths import setup


GUARDS = ("shield", "guard", "stall")


def prior_gap(x, p, s, j, side, grid):
    daily = x.daily[p, s]
    h = [daily[market.minute(d)] for d in x.days[j - 21 : j]]
    require(len(h) == 21 and min(u[6] for u in h) > 0 and h[-1][0] < market.minute(x.days[j]), "GAP_HISTORY")
    loss = max(0, max(side * (u[5] - v[2]) for u, v in zip(h, h[1:])))
    return prior.ceil(loss, grid) * grid


def flatten(kind, profit, friction, r, room, jump, age):
    if kind == "shield":
        return profit < friction
    if kind == "guard":
        return room < jump
    require(kind == "stall", "GUARD")
    return age >= 1 and 2 * profit < r


def trajectory(x, tape, i, k, kind, age, when, *, close_at, friction=0, quarter=False, trace=False, penetrate=False):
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
    distance, gain = initial(side, k.refs[0], op, k.distance, tick, kind)
    stop = origin - distance
    goal = None if gain is None else origin + gain
    carry = []
    worst = 0
    marks = []
    readings = []
    decisions = []
    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        start = market.minute(day)
        grid = market.grid(p, day)
        require(stop % grid == 0 and (goal is None or goal % grid == 0), "STOP_GRID")
        due = "roll" if x.primary(j, p) != s else "time" if j == i + age and kind != "overnight" else ""
        last = None
        diary = []
        reviewed = False
        flatten_now = False
        for row in bars(j):
            t = row[0]
            if t < first:
                continue
            require(row[6] > 0, "NO_VOLUME")
            if kind in GUARDS and not due and not reviewed and t >= start + 870:
                require(last is not None and t == start + 870, "REVIEW_CANDLE")
                reviewed = True
                profit = (last - op) * multiplier
                room = (side * last - stop) * fee.mult
                jump = prior_gap(x, p, s, j, side, grid) * fee.mult
                flatten_now = flatten(kind, profit, friction, distance * fee.mult, room, jump, j - i)
                if trace:
                    decisions.append([t, profit, room, jump, int(flatten_now)])
            clock = due or (
                "cut"
                if j in x.final and t >= start + 885
                else "shield"
                if flatten_now and t >= start + close_at
                else "day"
                if kind == "day" and t >= start + close_at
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
                    if decisions:
                        out["checks"] = decisions
                    out["carry"] = carry
                    out["r"] = distance * fee.mult
                    out["reward"] = None if gain is None else gain * fee.mult
                    require(len(carry) == j - i, "CARRY_DATES")
                return out
            last = price
            peak = max(peak, row[3])
            worst = min(worst, (low - origin) * fee.mult)
        if last is None or due or j in x.final or kind == "day" or flatten_now or j == i + age:
            return "unresolved"
        marks.append([(last - basis) * multiplier])
        basis = last
        water = max(water, side * basis)
        stop = max(stop, water - (3 if kind == "wide" else 2) * distance)
        if kind != "day" and side * basis - origin >= distance:
            stop = max(stop, origin)
        if trace:
            readings.append(diary)
    raise ValueError("SHORT_REPLAY")


def price(x, tape, i, k, age, first, kind, friction):
    """For protected trades also vary the liquidation clock, keeping the information cutoff fixed."""
    end = 885
    timed = kind in GUARDS or kind == "day"
    plan = {
        "base": (first, age, end),
        "delay": (first + 15, age, end),
        "plus5": (first + 5, age, end),
        "plus10": (first + 10, age, end),
        "shorter": (first, 3 * age // 4, 870 if timed else end),
        "longer": (first, 5 * age // 4, 890 if timed else end),
        "quarter": (first, age, end),
        "reverse": (first, age, end),
    }
    paths = {}
    for case, (minute, period, close) in plan.items():
        contract = k._replace(dirs=(-k.dirs[0],)) if case == "reverse" else k
        u = trajectory(
            x,
            tape,
            i,
            contract,
            kind,
            max(period, 1),
            minute,
            penetrate=case == "through",
            trace=case == "base",
            quarter=case == "quarter",
            close_at=close,
            friction=friction,
        )
        require(isinstance(u, dict) or u in ("band", "empty"), "PATH")
        if kind == "day" and isinstance(u, dict):
            require(u["through"] == x.days[i] and len(u["marks"]) == 1, "NO_CARRY")
        paths[case] = u
    return paths


def proposal(x, tape, i, a, rows, code, side):
    rule = SPECS[code]
    cutoff, first = SLOTS[rule["slot"]]
    spec = EXITS[rule["style"]]
    require(a.p == rule["p"] and rows[-1][0] + 15 == market.minute(x.days[i], cutoff), "VOTE_CLOCK")
    k, friction = setup(replace(a, am=tuple(rows)), side, spec)
    paths = price(x, tape, i, k, spec["age"], first, spec["kind"], friction)
    return dict(
        side=side,
        month=a.symbol,
        cut=cutoff,
        distance=k.distance * a.mult,
        risk=k.risk,
        reserve=k.reserve,
        friction=friction,
        paths=paths,
    )
