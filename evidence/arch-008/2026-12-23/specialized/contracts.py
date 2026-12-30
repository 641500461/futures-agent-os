"""Projection for one proposed unit. Integer fen per contract. No account or funding decision here."""

from __future__ import annotations

from typing import NamedTuple
from market_scope import costs, grid, minute, prior, require
from panel import morning
from swing_paths import parameters, charges, resolve


class Setup(NamedTuple):
    products: tuple
    symbols: tuple
    dirs: tuple
    refs: tuple
    bands: tuple
    distance: int
    trail: int
    target: int
    risk: int
    reserve: int
    legacy: bool = False


def rows(x, i, k):
    return [x.bars.get((i, p, s), ()) for p, s in zip(k.products, k.symbols, strict=True)]


def aligned(sessions):
    if len(sessions) == 1:
        return [(b,) for b in sessions[0] if b[6] > 0]
    right = {r[0]: r for r in sessions[1] if r[6] > 0}
    return [(b, right[b[0]]) for b in sessions[0] if b[6] > 0 and b[0] in right]


def setup(x, i, p, study, side, history):
    d = x.days[i]
    near, later = x.codes(i, p)
    require(side in (-1, 1), "SIGN")
    if study.kind == "prior":
        _, den, close, _, _ = history
        terms = parameters(p, "short" if study.key == "band" else "wave", d, den, close)
        return Setup(
            (p,),
            (near,),
            (side,),
            (close,),
            (terms.band,),
            terms.distance,
            terms.trail,
            terms.target,
            terms.risk,
            terms.reserved,
            True,
        )
    if study.kind == "curve":
        ps, syms = (p, p), (near, later)
    elif study.kind == "pair":
        ps, syms = (p, study.peer), (near, x.primary(i, study.peer))
    else:
        ps, syms = (p,), (near,)
    dirs = (side, -side)[: len(ps)]
    bars = [morning(x.bars[i, h, s], d) for h, s in zip(ps, syms, strict=True)]
    require(all(len(t) == 4 and all(r[6] for r in t) for t in bars), "SETUP_HOUR")
    ticks = tuple(grid(v, d) for v in ps)
    refs = tuple(t[-1][5] for t in bars)
    bands = tuple(max(1, prior.ceil(t[-1][3] - t[-1][4], 3 * k)) * k for t, k in zip(bars, ticks, strict=True))
    mults = [costs(v)[0].mult for v in ps]
    tc = sum(a * b for a, b in zip(ticks, mults, strict=True))
    if len(ps) == 1:
        anchor = bars[0][-1][4 if side == 1 else 3]
        dist = max(4 * ticks[0], abs(refs[0] - anchor) + ticks[0])
        loss = dist * mults[0]
    else:
        # Joint prices only at four matched 15m closes, never use asynchronous highs/lows.
        spread = [a[5] * mults[0] - b[5] * mults[1] for a, b in zip(*bars, strict=True)]
        loss = dist = max(4 * tc, prior.ceil(2 * sum(abs(a - b) for a, b in zip(spread, spread[1:])), 3))
    risk = loss + 4 * tc
    reserve = 0
    for h, tick, ref, band in zip(ps, ticks, refs, bands, strict=True):
        fee, rate, shock = costs(h)
        upper = ref + band + 2 * tick
        op = fee.fee(upper, fee.start)
        cl = max(fee.fee(upper + prior.ceil(loss, fee.mult), k) for k in (fee.today, fee.old))
        risk += shock * (op + cl)
        reserve += prior.ceil(upper * rate * fee.mult, 10000) + op * shock
    return Setup(ps, syms, dirs, refs, bands, dist, 2 * dist, 0, risk, reserve)


def cash(k, a, b):
    return [s * (q - u) * costs(p)[0].mult for p, s, u, q in zip(k.products, k.dirs, a, b, strict=True)]


def project(x, i, k, age, delay, flat=False):
    require(age > 0 and delay in (0, 1), "VARIANT")
    d = x.days[i]
    start = rows(x, i, k)
    if k.legacy:
        when = start[0][delay][0]
    else:
        when = minute(d, 630 + delay * 15)
    first = tuple(next((b for b in r if b[0] == when), None) for r in start)
    if not all(b and b[6] > 0 for b in first):
        return "empty"
    op = tuple(r[2] for r in first)
    if any(abs(q - u) > w for q, u, w in zip(op, k.refs, k.bands, strict=True)):
        return "band"
    held = len(k.products)
    side = k.dirs[0]
    stop = op[0] - side * k.distance
    target = op[0] + side * k.target if k.target else 0
    marks = []
    peak = list(op)
    mark = op
    water = op[0]
    worst = 0
    pending = False
    gap = 0
    tie = 0

    def record(reason, j, last, prices):
        done = reason != "open"
        last_day = x.days[j]
        terms = []
        margin = 0
        thin = False
        for n, p in enumerate(k.products):
            unit, tick = grid(p, d), grid(p, last_day)
            fee, rate, shock = costs(p)
            margin += prior.ceil(max(peak[n], prices[n]) * rate * fee.mult, 10000)
            thin |= any(b[6] < 5 or b[3] == b[4] for b in ((first[n], last[n]) if done else (first[n],)))
            a, b, c, e = charges(p, k.dirs[n], op[n], prices[n], unit, tick, i == j)
            terms.append(
                [a, b if done else 0, c, e if done else 0, unit * fee.mult, tick * fee.mult if done else 0, shock]
            )
        require(
            all(sum(v) == t for v, t in zip(zip(*marks, strict=True), cash(k, op, prices), strict=True)),
            "CASH_RECONCILIATION",
        )
        return dict(
            reason=reason,
            start=when,
            end=last[0][0] if done else minute(last_day, 900),
            through=last_day,
            margin=margin,
            worst=worst,
            gap=gap,
            thin=int(thin),
            tie=tie,
            costs=terms,
            marks=marks,
        )

    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        change = any(
            s != x.primary(j, p)
            for s, p in zip(k.symbols, k.products, strict=True)
            if p != k.products[0] or s == k.symbols[0]
        )
        due = "roll" if change else "time" if j == i + age else ""
        common = aligned(rows(x, j, k))
        if not common:
            raise ValueError("MISSING_COMMON_MARK")
        close = None
        for t in common:
            z = t[0][0]
            if z < when:
                continue
            deadline = due or (("flat" if flat else "cut") if (flat or j in x.final) and z == minute(day, 885) else "")
            if held == 1:
                require(stop % grid(k.products[0], day) == 0, "STOP_GRID")
                result = resolve(side, stop, target, t[0], deadline)
                if result:
                    reason, px, gap, tie = result
                    prices = (px,)
                    loss = side * (px - op[0])
                    if reason == "target" and t[0][2] != px and side * (t[0][2] - px) < 0:
                        loss = min(loss, side * (t[0][4 if side == 1 else 3] - op[0]))
                    worst = min(worst, loss * costs(k.products[0])[0].mult)
                    marks.append(cash(k, mark, prices))
                    return record(reason, j, t, prices)
            else:
                if pending or deadline:
                    prices = tuple(b[2] for b in t)
                    loss = sum(cash(k, op, prices))
                    gap = int(pending and loss < -k.distance)
                    worst = min(worst, loss)
                    marks.append(cash(k, mark, prices))
                    return record("spread" if pending else deadline, j, t, prices)
            # Worst is a conservative margin diagnostic only. It is never used to trigger a spread exit.
            adverse = [b[4 if s == 1 else 3] for s, b in zip(k.dirs, t, strict=True)]
            worst = min(worst, sum(cash(k, op, adverse)))
            peak = [max(a, b[3]) for a, b in zip(peak, t, strict=True)]
            close = tuple(b[5] for b in t)
            if held > 1:
                pending = sum(cash(k, op, close)) <= -k.distance
        require(close is not None and not due and not flat and j not in x.final, "MISSING_CLOCK_EXIT")
        marks.append(cash(k, mark, close))
        mark = close
        if held == 1:
            water = side * max(side * water, side * close[0])
            stop = side * max(side * stop, side * water - k.trail)
            require(side * (close[0] - stop) > 0, "BAD_TRAIL")
        if j == len(x.days) - 1:
            return record("open", j, common[-1], close)
    raise ValueError("NO_TERMINAL_MARK")
