"""Calendar-indexed matching. Limit and margin are known before checking the opening auction."""

from __future__ import annotations
from medium_source import DAYS, grid, costs, prior, require, span
from swing_paths import Terms, Result
from fine_ledger import settlement


def terms(p, d, total, previous, prior_hour):
    """Inputs in fen per unit. total sums 14 TRs. Prices never leave the native worker."""
    tick = grid(p, d)
    tariff, rate, shock = costs(p)
    require(total > 0 and previous > 0 and prior_hour >= 0 and prior_hour % tick == 0, "PRIOR_RANGE")
    distance = max(4 * tick, prior_hour + tick)
    step = max(distance, prior.ceil(220 * total, 1400 * tick) * tick)
    band = max(tick, total * 75 // (1400 * tick) * tick)
    maximum = previous + band + 2 * tick
    require(previous - band - distance > 2 * tick, "RANGE")
    charge = tariff.fee(maximum, tariff.start)
    closing = max(tariff.fee(maximum + distance, mode) for mode in (tariff.today, tariff.old))
    risk = (distance + 4 * tick) * tariff.mult + shock * (charge + closing)
    margin = prior.ceil(maximum * rate * tariff.mult, 10000) + shock * charge
    return Terms(distance, step, 0, band, risk, margin)


def replay(p, s, i, year_end, side, rule, ref, key, series, active=prior.lots):
    """Signed prices, first live opening in the quarter, then every liquid five-minute bar."""
    require(side in (-1, 1) and i < year_end and rule.target == 0, "PATH_SETUP")
    offset = 3 if key.startswith("late") else 0
    now = series[i, s]
    entry = next((b for b in now[offset : offset + 3] if b[6] > 0), None)
    if entry is None:
        return "empty"
    if abs(entry[2] - ref) > rule.band:
        return "band"
    fee, rate, _ = costs(p)
    age = span(key)
    peak = entry[2]
    basis = mark = side * peak
    stop = basis - rule.distance
    moves = worst = count = 0
    marks = []
    for j in range(i, min(year_end, i + age) + 1):
        day = DAYS[j]
        require(stop % grid(p, day) == 0, "STOP_STEP")
        change = active(p, day)[0] != s
        require(i != j or not change, "WRONG_CURRENT")
        deadlines = "roll" if change else "time" if j - i == age else None
        close = None
        for b in series[j, s][offset if j == i else 0 :]:
            if not b[6]:
                continue
            count += 1
            clock = deadlines or ("cut" if j == year_end and 885 <= b[0] % 1440 < 900 else None)
            opening = b[2] * side
            adverse = b[4] if side > 0 else -b[3]
            if opening <= stop or clock or adverse <= stop:
                at_open = opening <= stop or clock
                price = opening if at_open else stop
                reason = "stop" if opening <= stop or not clock else clock
                marks.append((price - mark) * fee.mult)
                peak = max(peak, price * side)
                worst = min(worst, price - basis)
                require(sum(marks) == (price - basis) * fee.mult and price % grid(p, day) == 0, "CASH_PATH")
                thin = any(a[6] < 5 or a[3] == a[4] for a in (entry, b))
                return Result(
                    reason,
                    entry[0],
                    b[0],
                    *settlement(p, DAYS, i, j, entry[2], price * side, side),
                    prior.ceil(peak * fee.mult * rate, 10000),
                    worst * fee.mult,
                    int(opening < stop),
                    int(thin),
                    0,
                    moves,
                    count,
                    marks,
                )
            worst = min(worst, adverse - basis)
            peak = max(peak, b[3])
            close = b[5] * side
        require(close is not None and not deadlines and j < year_end, "UNRESOLVED")
        marks.append((close - mark) * fee.mult)
        mark = close
        if mark - rule.trail > stop:
            moves += 1
            stop = mark - rule.trail
        require(stop < mark, "TRAIL")
    raise ValueError("MISSING_PATH")
