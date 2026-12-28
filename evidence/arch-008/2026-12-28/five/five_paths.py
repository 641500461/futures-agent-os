"""Forward exits on actual contract bars. Prices and bars do not leave the transient worker."""

from __future__ import annotations

from dataclasses import replace

from five_rules import CU, PRIORITY, old, market, prior, require
from rotation_paths import replay as previous
from spread_signals import terms
from fine_ledger import settlement, touch

LOCAL = ("local", "local_buffer", "local_shield", "protected")
BUFFER = ("buffer", "local_buffer", "protected")
SHIELD = ("shield", "local_shield", "protected")


def setup(a, post, intent, extra):
    """Rebase price and capital requirements at the actual decision quarter."""
    side, cut = intent.side, intent.cut
    if cut != 600:
        stamp = a.am[0][0] - 540 + cut - 15
        last = next(v for v in post if v[0] == stamp)
        require(last[6] > 0 and 600 < cut <= 690, "RETEST_CANDLE")
        a = replace(a, am=(*a.am, last))
    k = terms(a, None, side)
    if intent.exit in LOCAL:
        require(a.p == CU, "LOCAL_MARKET")
        limit = a.am[-1][4 if side == 1 else 3]
        floor = max(4, prior.ceil(2 * a.tr14, 70 * a.step)) * a.step
        dist = min(k.distance, max(floor, side * (a.ref - limit) + a.step))
        fee = market.costs(a.p)[0]
        high = a.ref + k.bands[0] + 2 * a.step
        charge = fee.fee(high, fee.start) + max(fee.fee(high + dist, q) for q in (fee.today, fee.old))
        risk = (dist + 4 * a.step) * a.mult + market.costs(a.p)[2] * charge
        require(risk <= k.risk and floor <= dist <= k.distance and dist % a.step == 0, "LOCAL_RISK")
        k = k._replace(distance=dist, trail=2 * dist, risk=risk)
    if intent.exit in BUFFER:
        require(a.p == CU and extra["buffer"] >= 0, "GAP_RESERVE")
        k = k._replace(risk=k.risk + extra["buffer"])
    return k


def flat(kind, elapsed, marked, launched, distance):
    if kind == "day":
        return "day"
    if kind in SHIELD and (marked is None or marked < distance):
        return "shield"
    if kind == "fade" and elapsed == 2 and not launched:
        return "fade"
    return ""


def trajectory(x, tape, i, k, kind, age, when, *, quarter=False, trace=False):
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
    stop = origin - k.distance
    goal = origin + 2 * k.distance if kind == "cap" else None
    worst = 0
    marks = []
    readings = []
    launched = False
    checks = []
    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        start = market.minute(day)
        require(stop % market.grid(p, day) == 0, "STOP_GRID")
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
                launched |= marked is not None and marked * 2 >= k.distance
                close_reason = flat(kind, j - i, marked, launched, k.distance)
                if trace and (kind in SHIELD or kind in ("fade", "day")):
                    checks.append([start + 870, None if marked is None else marked * fee.mult, close_reason])
            clock = due or ("cut" if j in x.final and t >= start + 885 else close_reason if t >= start + 885 else "")
            low = side * row[4 if side > 0 else 3]
            high = side * row[3 if side > 0 else 4]
            action = touch(low, high, row[2] * side, stop, goal, clock)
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
        stop = max(stop, water - k.trail)
        if kind == "lock" and side * basis - origin >= k.distance:
            stop = max(stop, origin)
        if trace:
            readings.append(diary)
    raise ValueError("SHORT_REPLAY")


def propose(x, tape, i, a, post, intent, extra):
    k = setup(a, post, intent, extra)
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
    if a.p in PRIORITY:
        plan.extend((f"plus{n}", k, age, first + n) for n in (5, 10))
    paths = {}
    for case, contract, period, minute in plan:
        opts = dict(quarter=case == "quarter", trace=case == "base")
        u = trajectory(x, tape, i, contract, intent.exit, period, minute, **opts)
        if intent.exit in ("hold", "buffer", "local", "local_buffer"):
            require(u == previous(x, tape, i, contract, period, minute, **opts), "MATCH_PREVIOUS_EXIT")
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
        buffer=extra["buffer"] if intent.exit in BUFFER else 0,
        paths=paths,
    )
