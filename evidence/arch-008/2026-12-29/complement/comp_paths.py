"""Replay modified overnight decisions and new late signals. Intraday trace format follows protect_paths."""

from __future__ import annotations

from dataclasses import replace

from comp_rules import DAYS, CU, Y, CF, EXITS, LATE, require
from protect_paths import setup, initial, action_at, market, prior, settlement, terms


def decision(kind, mark, r, fee, delta, recent, quarter):
    if kind == "day":
        return "day"
    if kind == "lock":
        return ""
    require(kind in EXITS and r > 0, "CHECK_RULE")
    if mark is None:
        return "shield"
    if kind == "CA":
        ok = mark >= r
    elif kind == "CH":
        ok = 2 * mark >= r and mark >= fee
    elif kind == "CS":
        ok = mark + delta >= r and mark >= fee
    else:
        count = 1 if quarter else 3
        ok = mark >= fee and len(recent) == count and recent[-1] == mark and sum(recent) >= r * count
    return "" if ok else "shield"


def trajectory(x, tape, i, k, kind, age, when, *, friction, quarter=False, trace=False, close_at=885):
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
    reference = op
    if kind == "CS":
        reference = next((v[2] for v in bars(i) if v[0] == market.minute(x.days[i], 630)), op)
        require(i >= 0 and when >= 630, "ANCHOR_TIME")
    if abs(op - k.refs[0]) > k.bands[0]:
        return "band"
    fee, rate, shock = market.costs(p)
    multiplier = side * fee.mult
    peak = basis = op
    origin = water = side * op
    tick = market.grid(p, x.days[i])
    distance, gain = initial(side, k.refs[0], op, k.distance, tick, "local")
    require(gain is None and kind in ("CA", "CS", "CM", "CH", "day", "lock"), "NO_TARGET")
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
        recent = []
        close_reason = ""
        for row in bars(j):
            t = row[0]
            if t < first:
                continue
            require(row[6] > 0, "NO_VOLUME")
            if not checked and t >= start + 870 and not due:
                checked = True
                profit = None if marked is None else marked * fee.mult
                r = distance * fee.mult
                delta = (op - reference) * multiplier
                close_reason = decision(kind, profit, r, friction, delta, recent, quarter)
                if trace and kind != "lock":
                    receipt = [start + 870, profit, close_reason]
                    if kind in ("CS", "CM", "CH"):
                        receipt += [delta, list(recent)]
                    checks.append(receipt)
            clock = due or (
                "cut" if j in x.final and t >= start + 885 else close_reason if t >= start + close_at else ""
            )
            low = side * row[4 if side > 0 else 3]
            high = side * row[3 if side > 0 else 4]
            if trace and last is None and j > i:
                # First executable open of the next exchange trading date, possibly night.
                carry.append([t, (row[2] - basis) * multiplier, (side * basis - stop) * fee.mult])
            action = action_at(low, high, row[2] * side, stop, goal, clock, 0)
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
            if start + 855 <= t < start + 870:
                recent.append((price - op) * multiplier)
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


def price(x, tape, i, k, age, first, kind, friction):
    """Entry clocks are fixed before observing the opening print. 14:30, 14:45 or 14:50 day exits."""
    plan = {
        "base": (first, age, 885),
        "delay": (first + 15, age, 885),
        "plus5": (first + 5, age, 885),
        "plus10": (first + 10, age, 885),
        "shorter": (first, 3 * age // 4, 870 if kind == "day" else 885),
        "longer": (first, 5 * age // 4, 890 if kind == "day" else 885),
        "quarter": (first, age, 885),
        "reverse": (first, age, 885),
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
            friction=friction,
            trace=case == "base",
            quarter=case == "quarter",
            close_at=close,
        )
        require(isinstance(u, dict) or u in ("band", "empty"), "PATH")
        if kind == "day" and isinstance(u, dict):
            require(u["through"] == x.days[i] and len(u["marks"]) == 1, "NO_CARRY")
        paths[case] = u
    return paths


def copper(x, tape, i, a, post, intent, extra, control):
    k, band, friction = setup(a, post, intent, extra)
    require(
        a.p == CU and intent.exit == "local_shield" and intent.age == 8 and intent.cut == 600 and not band,
        "COPPER_PLAN",
    )
    out = {}
    for code in EXITS:
        paths = price(x, tape, i, k, intent.age, 630, code, friction)
        if code == "CA":
            require(paths == control["paths"], "ORIGINAL_COPPER_PATH")
        else:
            out[code] = paths
    return out


def late_terms(a, post, side, age):
    require(a.p in (CF, Y) and age in (0, 4) and len(post) == 5, "LATE_PLAN")
    observed = replace(a, am=(*a.am, *post))
    raw = terms(observed, None, side)
    step = a.step
    divisor = 56 if not age else 35
    dist = max(4, prior.ceil(a.tr14, divisor * step)) * step
    fee, rate, shock = market.costs(a.p)
    upper = observed.ref + raw.bands[0] + 2 * step
    opening = fee.fee(upper, fee.start)
    closing = max(fee.fee(upper + dist, rt) for rt in (fee.today, fee.old))
    friction = 4 * step * a.mult + shock * (opening + closing)
    require(
        raw.refs == (post[-1][5],) and raw.reserve == prior.ceil(upper * rate * a.mult, 10000) + shock * opening,
        "LUNCH_TERMS",
    )
    return raw._replace(distance=dist, trail=2 * dist, risk=dist * a.mult + friction), friction


def afternoon_trade(x, tape, i, a, post, code, side):
    p, _, age, _ = LATE[code]
    require(a.p == p and post[-1][0] == market.minute(DAYS[i], 675), "LUNCH_CLOCK")
    k, friction = late_terms(a, post, side, age)
    paths = price(x, tape, i, k, age, 825, "lock" if age else "day", friction)
    return dict(
        side=side,
        month=a.symbol,
        cut=810,
        distance=k.distance * a.mult,
        risk=k.risk,
        reserve=k.reserve,
        friction=friction,
        paths=paths,
    )
