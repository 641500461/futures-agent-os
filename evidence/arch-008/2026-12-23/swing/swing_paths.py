"""One-lot cash projections. Only after entry do we consult future bars or later main assignments."""

from __future__ import annotations

from collections import Counter
from typing import NamedTuple

from swing_base import HOLDS, WORK, PRODUCTS, ceil, costs, grid, lots, require, publish
from swing_rules import signals, RULES


class Terms(NamedTuple):
    # Initial stop, trailing distance, optional target and admissible band, all in fen per unit.
    distance: int
    trail: int
    target: int
    band: int
    risk: int
    reserved: int


class Result(NamedTuple):
    # Entry date is the key. A mark is a change in the one-lot market value since the preceding close.
    reason: str
    start_minute: int
    end_minute: int
    opening: int
    closing: int
    opening2: int
    closing2: int
    in_tick: int
    out_tick: int
    margin: int
    worst: int
    gap: int
    thin: int
    tie: int
    moves: int
    bars: int
    marks: list


def parameters(p, plan, day, den, reference):
    """Risk and funding computed before seeing the opening price. den = sum of prior 14 true ranges."""
    fee, rate, shock = costs(p)
    tick = grid(p, day)
    _, s, t, g = HOLDS[plan]

    def distance(x):
        return ceil(den * x, 1400 * tick) * tick

    base = max(tick * 4, distance(s))
    trail = max(base, distance(t))
    target = max(base + tick, distance(g)) if g else 0
    band = max(tick, den * 75 // (1400 * tick) * tick)
    upper = reference + band + tick * 2
    require(reference - band - base > 2 * tick, "RANGE")
    op = fee.fee(upper, fee.start)
    closing = max(fee.fee(upper + base, f) for f in (fee.today, fee.old))
    risk = (base + 4 * tick) * fee.mult + (op + closing) * shock
    reserve = ceil(upper * fee.mult * rate, 10000) + shock * op
    return Terms(base, trail, target, band, risk, reserve)


def duration(plan, case):
    n = HOLDS[plan][0]
    return {"shorter": n * 3 // 4, "longer": n * 5 // 4}.get(case, n)


def charges(p, side, opening, closing, unit, last, same):
    fee = costs(p)[0]

    def calc(k):
        q = closing - side * k * last
        out = fee.fee(q, fee.old)
        if same:
            out = max(out, fee.fee(q, fee.today))
        return fee.fee(opening + side * k * unit, fee.start), out

    return *calc(1), *calc(2)


def resolve(side, stop, take, b, deadline):
    """First print resolves gaps. Then a clock exit, then intrabar protection with loss priority."""
    o, h, low = b[2:5]
    if side * (o - stop) <= 0:
        return "stop", o, int(o != stop), 0
    if take and side * (o - take) >= 0:
        return "target", take, 0, 0
    if deadline:
        return deadline, o, 0, 0
    hit = low <= stop if side == 1 else h >= stop
    win = take and (h >= take if side == 1 else low <= take)
    if hit:
        return "stop", stop, 0, int(bool(win))
    if win:
        return "target", take, 0, 0
    return None


def run_path(p, s, dates, entry_i, year_end, side, levels, reference, age, delay, sessions, contract=lots):
    require(side in (-1, 1) and delay in (0, 1) and entry_i < year_end and age > 0, "ORDER_PARAMS")
    start = dates[entry_i]
    unit = grid(p, start)
    fee, rate, _ = costs(p)
    bar = sessions[entry_i, p, s][delay]
    if not bar[6]:
        return "empty"
    price = bar[2]
    if abs(price - reference) > levels.band:
        return "band"
    stop = price - side * levels.distance
    target = price + side * levels.target if levels.target else 0
    worst = moves = bars = 0
    water = mark = peak = price
    marks = []
    for i in range(entry_i, min(entry_i + age, year_end) + 1):
        day = dates[i]
        tick = grid(p, day)
        require(stop % tick == 0 and target % tick == 0, "LEVEL_GRID")
        change = contract(p, day)[0] != s
        require(not change or i != entry_i, "OPENING_MONTH")
        rows = sessions[i, p, s]
        due = "roll" if change else "time" if i - entry_i == age else None
        close = None
        for j, b in enumerate(rows):
            if (i == entry_i and j < delay) or not b[6]:
                continue
            bars += 1
            event = resolve(side, stop, target, b, due or ("cut" if i == year_end and b[0] % 1440 == 885 else None))
            if event is not None:
                reason, px, gap, tie = event
                peak = max(peak, px)
                # Bound adverse movement by the stop unless the first print skipped it.
                unfavorable = side * (px - price)
                if reason == "target" and b[2] != px and side * (b[2] - px) < 0:
                    unfavorable = min(unfavorable, side * ((b[4] if side == 1 else b[3]) - price))
                worst = min(worst, unfavorable)
                marks.append(side * (px - mark) * fee.mult)
                require(sum(marks) == side * (px - price) * fee.mult, "MARK_CASH")
                thin = int(min(bar[6], b[6]) < 5 or bar[3] == bar[4] or b[3] == b[4])
                return Result(
                    reason,
                    bar[0],
                    b[0],
                    *charges(p, side, price, px, unit, tick, i == entry_i),
                    unit * fee.mult,
                    tick * fee.mult,
                    ceil(peak * rate * fee.mult, 10000),
                    worst * fee.mult,
                    gap,
                    thin,
                    tie,
                    moves,
                    bars,
                    marks,
                )
            worst = min(worst, side * ((b[4] if side == 1 else b[3]) - price))
            peak = max(peak, b[3])
            close = b[5]
        require(close is not None and not due and i < year_end, "NO_EXIT_OR_MARK")
        marks.append(side * (close - mark) * fee.mult)
        mark = close
        water = side * max(side * water, side * mark)
        new = side * max(side * stop, side * water - levels.trail)
        moves += int(new != stop)
        require(side * (new - stop) >= 0 and side * (close - new) > 0, "BAD_TRAIL")
        stop = new
    raise ValueError("NO_EXIT")


def file(n):
    return WORK / "batches" / f"{n:03}.json.gz"


def event_id(scope, side, variant):
    return scope[0] + ("+" if side == 1 else "-") + variant


def project(n, days, lo, hi, year_end, features, market, coverage, pace):
    records = {p: [] for p in PRODUCTS}
    counts = Counter()
    for i in range(lo, hi):
        day = days[i]
        for p in PRODUCTS:
            s = lots(p, day)[0]
            if not s:
                continue
            if p not in features.get(i, {}):
                records[p].append([day, s, None, {}, {}])
                continue
            f, den, close = features[i][p]
            votes = signals(p, f)
            variants = {(RULES[name][0], side) for name, side in votes.items()}
            checks = {}
            paths = {}
            for horizon in HOLDS:
                plan = parameters(p, horizon, day, den, close)
                checks[horizon] = (plan.risk, plan.reserved)
                for side in (1, -1):
                    labels = ["base"]
                    if (horizon, side) in variants:
                        labels += ["delay", "shorter", "longer"]
                    for label in labels:
                        value = run_path(
                            p,
                            s,
                            days,
                            i,
                            year_end,
                            side,
                            plan,
                            close,
                            duration(horizon, label),
                            int(label == "delay"),
                            market,
                        )
                        paths[event_id(horizon, side, label)] = value
                        counts[value if isinstance(value, str) else value.reason] += 1
            records[p].append([day, s, f, checks, paths])
        if i % 5 == 0:
            pace.pace()
    publish(
        file(n), dict(first=days[lo], last=days[hi - 1], records=records, coverage=dict(coverage), events=dict(counts))
    )
