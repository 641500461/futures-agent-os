"""Single-contract replay on exchange K-lines. All prices are transient. Only derived paths are saved."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

from protect_rules import CU, PP, market, prior, old, require
from five_paths import setup as original_setup
from spread_signals import terms
from fine_ledger import settlement, touch

RATIOS = {"cap": 4, "cap15": 3, "cap25": 5, "fixed_cap": 4}
DAY = {"day", "local_day", "fixed_day"}
SHIELD = {"local_shield", "fixed_shield"}
GAP = {"local_gap", "fixed_gap", "fixed_week"}
FIXED = {"fixed", "fixed_cap", "fixed_shield", "fixed_day", "fixed_gap", "fixed_week"}
CASES = {"base", "delay", "shorter", "longer", "reverse", "quarter", "plus5", "plus10"}


def setup(a, post, intent, extra):
    """Lock cash requirements at the confirmation close. Do not price the future fill."""
    kind = intent.exit
    if kind not in FIXED:
        require(
            kind in {"hold", "cap", "cap15", "cap25", "day", "lock", "local", "local_day", "local_shield", "local_gap"},
            "RULE",
        )
        parent = replace(intent, exit="local") if kind.startswith("local") else intent
        k = original_setup(a, post, parent, extra)
        return k, 0, k.risk - k.distance * a.mult
    side = intent.side
    require(a.p in (CU, PP), "ANCHOR_PRODUCT")
    if intent.cut != 600:
        stamp = a.am[0][0] - 540 + intent.cut - 15
        candle = next(v for v in post if v[0] == stamp)
        require(candle[6] > 0 and 600 < intent.cut <= 690, "RETEST")
        a = replace(a, am=(*a.am, candle))
    k = terms(a, None, side)
    extreme = a.am[-1][4 if side == 1 else 3]
    floor = max(4, prior.ceil(2 * a.tr14, 70 * a.step)) * a.step
    dist = max(floor, side * (a.ref - extreme) + a.step)
    worst = dist + k.bands[0]
    fee, _, shock = market.costs(a.p)
    high = a.ref + k.bands[0] + 2 * a.step
    friction = 4 * a.step * a.mult + shock * (
        fee.fee(high, fee.start) + max(fee.fee(high + worst, rt) for rt in (fee.today, fee.old))
    )
    require(dist > k.bands[0] and dist % a.step == 0, "FIXED_DISTANCE")
    return k._replace(distance=dist, trail=2 * dist, risk=worst * a.mult + friction), k.bands[0] * a.mult, friction


def flat(kind, day, marked, r, room, friction, buffer):
    """Profit, room, friction and buffer are all signed cash amounts in fen."""
    if kind in DAY:
        return "day"
    if kind in SHIELD and (marked is None or marked < r):
        return "shield"
    if kind in GAP:
        if kind == "fixed_week" and date.fromisoformat(day).weekday() == 4:
            return "friday"
        if marked is None or marked < friction or room < buffer:
            return "guard"
    return ""


def initial(side, reference, opening, dist, step, kind):
    actual = dist + (opening - reference) * side if kind in FIXED else dist
    require(actual > 0 and actual % step == 0, "LIVE_DISTANCE")
    goal = prior.ceil(actual * RATIOS[kind], 2 * step) * step if kind in RATIOS else None
    return actual, goal


def action_at(low, high, op, stop, goal, clock, through):
    """Stricter fill needs a penetration. No improved execution at a favorable gap."""
    result = touch(low, high, op, stop, None if goal is None else goal + through, clock)
    if result and result[1] == "target":
        return (goal, *result[1:])
    return result


def trajectory(x, tape, i, k, kind, age, when, *, friction, buffer, quarter=False, trace=False, penetrate=False):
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
    checks = []
    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        start = market.minute(day)
        grid = market.grid(p, day)
        require(stop % grid == 0 and (goal is None or goal % grid == 0), "STOP_GRID")
        due = "roll" if x.primary(j, p) != s else "time" if j == i + age else ""
        last = marked = None
        checked = False
        diary = []
        close_reason = ""
        for row in bars(j):
            t = row[0]
            if t < first:
                continue
            require(row[6] > 0, "NO_VOLUME")
            if not checked and t >= start + 870 and not due:
                checked = True
                profit = None if marked is None else marked * fee.mult
                room = None if marked is None else (origin + marked - stop) * fee.mult
                close_reason = flat(kind, day, profit, distance * fee.mult, room, friction, buffer)
                if trace and kind in SHIELD | DAY | GAP:
                    checks.append([start + 870, profit, close_reason])
                    if kind in GAP:
                        checks[-1].append(room)
            clock = due or ("cut" if j in x.final and t >= start + 885 else close_reason if t >= start + 885 else "")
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
                    if checks:
                        out["checks"] = checks
                return out
            if t + (15 if quarter else 5) == start + 870:
                marked = price * side - origin
            last = price
            peak = max(peak, row[3])
            worst = min(worst, (low - origin) * fee.mult)
        if last is None or due or j in x.final or close_reason:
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


def propose(x, tape, i, a, post, intent, extra):
    k, band, friction = setup(a, post, intent, extra)
    buffer = extra.get("buffer", 0)
    age = intent.age
    first = old.entry(intent.cut)
    plan = [
        ("base", k, age, first),
        ("delay", k, age, old.entry(intent.cut, 1)),
        ("shorter", k, 3 * age // 4, first),
        ("longer", k, 5 * age // 4, first),
        ("reverse", k._replace(dirs=(-intent.side,)), age, first),
        ("quarter", k, age, first),
    ]
    plan.extend((f"plus{n}", k, age, first + n) for n in (5, 10))
    if intent.exit in RATIOS:
        plan.append(("through", k, age, first))
    paths = {}
    for case, contract, period, minute in plan:
        opts = dict(
            friction=friction,
            buffer=buffer,
            quarter=case == "quarter",
            trace=case == "base",
            penetrate=case == "through",
        )
        u = trajectory(x, tape, i, contract, intent.exit, period, minute, **opts)
        paths[case] = u
    return dict(
        products=[a.p],
        months=[a.symbol],
        side=intent.side,
        cut=intent.cut,
        age=age,
        exit=intent.exit,
        branch=intent.leg,
        risk=k.risk,
        reserve=k.reserve,
        distance=k.distance * a.mult,
        buffer=0,
        entry_band=band,
        friction=friction,
        gap95=buffer,
        paths=paths,
    )
