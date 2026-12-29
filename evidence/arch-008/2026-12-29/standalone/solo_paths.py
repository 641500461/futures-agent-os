"""Five-minute single-contract exits based on protect_paths with a next-session day clock."""

from __future__ import annotations

from dataclasses import replace

from solo_rules import GROUP, SPECS, EXITS, SLOTS, require
from protect_paths import initial, action_at, market, prior, settlement, terms


def trajectory(x, tape, i, k, kind, age, when, *, close_at, quarter=False, trace=False, penetrate=False):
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
    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        start = market.minute(day)
        grid = market.grid(p, day)
        require(stop % grid == 0 and (goal is None or goal % grid == 0), "STOP_GRID")
        due = "roll" if x.primary(j, p) != s else "time" if j == i + age and kind != "overnight" else ""
        last = None
        diary = []
        for row in bars(j):
            t = row[0]
            if t < first:
                continue
            require(row[6] > 0, "NO_VOLUME")
            clock = due or (
                "cut"
                if j in x.final and t >= start + 885
                else "time"
                if kind == "overnight" and j > i and t >= start + close_at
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
                    out["carry"] = carry
                    out["r"] = distance * fee.mult
                    out["reward"] = None if gain is None else gain * fee.mult
                    require(len(carry) == j - i, "CARRY_DATES")
                return out
            last = price
            peak = max(peak, row[3])
            worst = min(worst, (low - origin) * fee.mult)
        if last is None or due or j in x.final or kind == "day" or j == i + age:
            return "unresolved"
        marks.append([(last - basis) * multiplier])
        basis = last
        water = max(water, side * basis)
        stop = max(stop, water - 2 * distance)
        if kind == "lock" and side * basis - origin >= distance:
            stop = max(stop, origin)
        if trace:
            readings.append(diary)
    raise ValueError("SHORT_REPLAY")


def price(x, tape, i, k, age, first, kind):
    """Late entries cannot use the first five minutes of the next exchange day as a timed night exit."""
    end = 600 if kind == "overnight" else 885
    plan = {
        "base": (first, age, end),
        "delay": (first + 15, age, end),
        "plus5": (first + 5, age, end),
        "plus10": (first + 10, age, end),
        "shorter": (first, 3 * age // 4, 585 if kind == "overnight" else 870 if kind == "day" else end),
        "longer": (first, 5 * age // 4, 630 if kind == "overnight" else 890 if kind == "day" else end),
        "quarter": (first, age, end),
        "reverse": (first, age, end),
    }
    if kind == "cap":
        plan["through"] = (first, age, end)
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
        )
        require(isinstance(u, dict) or u in ("band", "empty"), "PATH")
        if kind == "day" and isinstance(u, dict):
            require(u["through"] == x.days[i] and len(u["marks"]) == 1, "NO_CARRY")
        paths[case] = u
    return paths


def setup(observed, side, spec):
    raw = terms(observed, None, side)
    step = observed.step
    pct = spec["dist_pct"][GROUP.index(observed.p)]
    dist = max(4, prior.ceil(observed.tr14 * pct, 1400 * step)) * step
    fee, rate, shock = market.costs(observed.p)
    upper = observed.ref + raw.bands[0] + 2 * step
    opening = fee.fee(upper, fee.start)
    closing = max(fee.fee(upper + dist, rt) for rt in (fee.today, fee.old))
    friction = 4 * step * observed.mult + shock * (opening + closing)
    require(
        raw.refs == (observed.am[-1][5],)
        and raw.reserve == prior.ceil(upper * rate * observed.mult, 10000) + shock * opening,
        "CASH_TERMS",
    )
    return raw._replace(distance=dist, trail=2 * dist, risk=dist * observed.mult + friction), friction


def proposal(x, tape, i, a, rows, code, side):
    rule = SPECS[code]
    cutoff, first = SLOTS[rule["slot"]]
    spec = EXITS[rule["style"]]
    require(a.p == rule["p"] and rows[-1][0] + 15 == market.minute(x.days[i], cutoff), "VOTE_CLOCK")
    k, friction = setup(replace(a, am=tuple(rows)), side, spec)
    paths = price(x, tape, i, k, spec["age"], first, spec["kind"])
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
