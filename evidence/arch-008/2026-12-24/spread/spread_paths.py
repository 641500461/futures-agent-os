"""Execute a pre-priced hypothetical unit in common 5m time. Only derived cash movements survive."""

from __future__ import annotations

from spread_source import market, prior, require
from spread_signals import DESIGN, terms
from contracts import project
from fine_ledger import touch, settlement


def synchronise(five, j, k):
    """Explicit intersection, including rolls. Do not advance a single available leg."""
    slots = [five.get((j, p, s), {}) for p, s in zip(k.products, k.symbols, strict=True)]
    for stamp, first in slots[0].items():
        if len(slots) == 1:
            yield (first,)
        elif stamp in slots[1]:
            yield (first, slots[1][stamp])


def traded(x, five, i, k, age, delay, details):
    """5m entry and exits. A 15m spread-stop decision can use only the previous common quarter."""
    require(age > 0 and delay in (0, 1) and len(k.products) in (1, 2) and not k.legacy, "PLAN")
    d = x.days[i]
    first = market.minute(d, 630 + 15 * delay)
    slots = list(zip(k.products, k.symbols, strict=True))
    entry = [five.get((i, p, s), {}).get(first) for p, s in slots]
    if not all(entry):
        return "empty"
    opening = tuple(t[2] for t in entry)
    if any(abs(px - ref) > band for px, ref, band in zip(opening, k.refs, k.bands, strict=True)):
        return "band"
    costs = [market.costs(p) for p, s in slots]
    mult = [side * leg[0].mult for side, leg in zip(k.dirs, costs, strict=True)]
    n = len(slots)
    sign = k.dirs[0]

    def cash(a, b):
        return [(v - u) * m for u, v, m in zip(a, b, mult, strict=True)]

    def total(prices):
        return sum((v - u) * m for u, v, m in zip(opening, prices, mult, strict=True))

    marks = []
    peak = list(opening)
    adverse = 0
    basis = opening
    water = sign * opening[0]
    stop = water - k.distance
    readings = []
    previous = None
    last_group = None

    def close(how, j, prices, bars, gap):
        stamp = bars[0][0]
        marks.append(cash(basis, prices))
        totals = cash(opening, prices)
        require([sum(v) for v in zip(*marks, strict=True)] == totals and j - i + 1 == len(marks), "CUMULATIVE_CASH")
        require(len(bars) == n and all(t[0] == stamp and t[6] > 0 for t in bars), "COMMON_FILL")
        if details:
            record(stamp, sum(totals))
            readings.append(diary)
        fees = []
        margin = 0
        for h, (p, s) in enumerate(slots):
            fee, rate, shock = costs[h]
            fees.append([*settlement(p, x.days, i, j, opening[h], prices[h], k.dirs[h]), shock])
            margin += prior.ceil(max(peak[h], prices[h]) * rate * fee.mult, 10000)
        out = dict(
            reason=how,
            start=first,
            end=stamp,
            through=x.days[j],
            margin=margin,
            worst=min(adverse, sum(totals)),
            gap=int(gap),
            thin=int(any(b[6] < 5 or b[3] == b[4] for b in (*entry, *bars))),
            tie=0,
            costs=fees,
            marks=marks,
        )
        if details:
            out["trace"] = readings
            if n == 2:
                # Price impact sensitivity. Original decision and exit clocks are deliberately unchanged.
                s = k.dirs[1]
                a = entry[1][3 if s > 0 else 4]
                b = bars[1][4 if s > 0 else 3]
                left = (a - opening[1]) * mult[1]
                right = (prices[1] - b) * mult[1]
                require(min(left, right) >= 0, "SPREAD_IMPACT")
                op, cl, *_ = settlement(slots[1][0], x.days, i, j, a, b, s)
                out["impact"] = [left, right, op, cl]
        return out

    def record(stamp, amount):
        # Five-minute close extrema and last common observation. Never used to generate a signal.
        if not diary:
            diary.extend([stamp, amount, stamp, amount, stamp])
        if amount < diary[1]:
            diary[:2] = [stamp, amount]
        if amount > diary[3]:
            diary[2:4] = [stamp, amount]
        diary[-1] = stamp

    for j in range(i, min(len(x.days), i + age + 1)):
        day = x.days[j]
        change = any(x.primary(j, p) != s for h, (p, s) in enumerate(slots) if h == 0 or p != slots[0][0])
        due = "roll" if change else "time" if j == i + age else ""
        diary = []
        mark = None
        cutoff = market.minute(day, 885) if j in x.final else None
        if n == 1:
            require(stop % market.grid(slots[0][0], day) == 0, "STOP_GRID")
        for bars in synchronise(five, j, k):
            t = bars[0][0]
            if t < first:
                continue
            deadline = due or ("cut" if cutoff is not None and t >= cutoff else "")
            if n == 1:
                b = bars[0]
                action = touch(
                    min(b[3] * sign, b[4] * sign), max(b[3] * sign, b[4] * sign), b[2] * sign, stop, None, deadline
                )
                if action:
                    px, reason, gap, _ = action
                    return close(reason, j, (px * sign,), bars, gap)
            else:
                group = t // 15
                hit = last_group is not None and group != last_group and previous <= -k.distance
                if hit or deadline:
                    exits = tuple(v[2] for v in bars)
                    return close("spread" if hit else deadline, j, exits, bars, hit and total(exits) < -k.distance)
                last_group = group
            mark = tuple(r[5] for r in bars)
            for h, b in enumerate(bars):
                peak[h] = max(peak[h], b[3])
            low = tuple(b[4 if s > 0 else 3] for b, s in zip(bars, k.dirs, strict=True))
            adverse = min(adverse, total(low))
            previous = total(mark)
            if details:
                record(t, previous)
        if mark is None or due or cutoff is not None:
            return "unresolved"
        marks.append(cash(basis, mark))
        if details:
            readings.append(diary)
        basis = mark
        if n == 1:
            water = max(water, sign * mark[0])
            stop = max(stop, water - k.trail)
    raise ValueError("PROJECTION_TOO_SHORT")


def alternative(x, i, k, age):
    try:
        record = project(x, i, k, age, 0)
        require(isinstance(record, str) or record["reason"] != "open", "COARSE_OPEN")
        return record
    except ValueError as exc:
        if str(exc) not in ("MISSING_COMMON_MARK", "MISSING_CLOCK_EXIT"):
            raise
        return "unresolved"


def proposal(x, five, i, key, side, a, b):
    k = terms(a, b, side)
    age = DESIGN[key][2]
    reverse = k._replace(dirs=tuple(-d for d in k.dirs))
    paths = {
        tag: traded(x, five, i, plan, horizon, delay, tag == "base")
        for tag, plan, horizon, delay in (
            ("base", k, age, 0),
            ("delay", k, age, 1),
            ("shorter", k, age * 3 // 4, 0),
            ("longer", k, age * 5 // 4, 0),
            ("reverse", reverse, age, 0),
        )
    }
    paths["quarter"] = alternative(x, i, k, age)
    return dict(products=k.products, months=k.symbols, side=side, risk=k.risk, reserve=k.reserve, paths=paths)
