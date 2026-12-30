"""Separate five-minute execution path for a fixed, pre-priced proposal. No signal reselection."""

from __future__ import annotations

from market_scope import minute, prior, costs, require
from fine_ledger import settlement, touch


def fine_path(x, five, i, terms, life, delay):
    """Check both legs at the same time, retaining quarter-close spread decisions."""
    symbols = list(zip(terms.products, terms.symbols, strict=True))
    sign = terms.dirs
    count = len(symbols)
    d = x.days[i]
    start = minute(d, 645 if delay else 630)

    def join(j):
        raw = [five.get((j, p, s), {}) for p, s in symbols]
        common = [{q[0]: q for q in x.bars.get((j, p, s), ()) if q[6]} for p, s in symbols]
        for time, first in common[0].items():
            if time < start or (count > 1 and time not in common[1]):
                continue
            rows = [raw[k][time] for k in range(count)]
            yield time, rows, tuple(r[time][5] for r in common)

    entry = [five.get((i, p, s), {}).get(start) for p, s in symbols]
    if any(not e or not e[0][6] for e in entry):
        return "empty"
    op = tuple(row[0][2] for row in entry)
    if any(abs(q - r) > b for q, r, b in zip(op, terms.refs, terms.bands, strict=True)):
        return "band"
    factors = [costs(p)[0].mult * side for (p, s), side in zip(symbols, sign, strict=True)]

    def change(start, finish):
        return [(y - x) * m for x, y, m in zip(start, finish, factors, strict=True)]

    peak = list(op)
    worst = 0
    marks = []
    mark = op
    stop = sign[0] * op[0] - terms.distance
    water = sign[0] * op[0]
    triggered = False
    thin = any(row[0][6] < 5 or row[0][3] == row[0][4] for row in entry)

    def exit_now(reason, day, exits, bars, gap):
        marks.append(change(mark, exits))
        require([sum(col) for col in zip(*marks, strict=True)] == change(op, exits), "FINE_MARK")
        fees = []
        margin = 0
        for index, (p, s) in enumerate(symbols):
            m = costs(p)
            row = settlement(p, x.days, i, day, op[index], exits[index], sign[index])
            fees.append([*row, m[2]])
            margin += prior.ceil(max(peak[index], exits[index]) * m[0].mult * m[1], 10000)
        scant = thin or any(t[6] < 5 or t[3] == t[4] for t in bars)
        return dict(
            start=start,
            end=bars[0][0],
            through=x.days[day],
            reason=reason,
            thin=int(scant),
            gap=gap,
            margin=margin,
            marks=marks,
            tie=0,
            costs=fees,
            worst=min(worst, sum(change(op, exits))),
        )

    for j in range(i, min(i + life + 1, len(x.days))):
        day = x.days[j]
        old = any(x.primary(j, p) != s for ix, (p, s) in enumerate(symbols) if ix == 0 or p != symbols[0][0])
        deadline = "roll" if old else "time" if j == i + life else None
        close = None
        for z, units, quarter in join(j):
            if j in x.final and z == minute(day, 885):
                deadline = deadline or "cut"
            for part in zip(*units, strict=True):
                if not all(r[6] for r in part):
                    continue
                require(len({r[0] for r in part}) == 1, "FINE_CLOCK")
                if count == 1:
                    b = part[0]
                    a = sign[0]
                    outcome = touch(min(b[3] * a, b[4] * a), max(b[3] * a, b[4] * a), b[2] * a, stop, None, deadline)
                    if outcome:
                        val, reason, gap, _ = outcome
                        return exit_now(reason, j, (val * a,), part, gap)
                elif deadline or triggered:
                    exits = tuple(r[2] for r in part)
                    return exit_now(
                        "spread" if triggered else deadline,
                        j,
                        exits,
                        part,
                        int(triggered and sum(change(op, exits)) < -terms.distance),
                    )
                for h, r in enumerate(part):
                    peak[h] = max(peak[h], r[3])
                extreme = tuple(b[4 if s == 1 else 3] for b, s in zip(part, sign, strict=True))
                worst = min(worst, sum(change(op, extreme)))
            close = quarter
            # A stop still pending for want of a common price remains pending.
            if count == 2 and sum(change(op, close)) <= -terms.distance:
                triggered = True
        if close is None or deadline or j in x.final:
            return "unresolved"
        marks.append(change(mark, close))
        mark = close
        if count == 1:
            water = max(water, sign[0] * close[0])
            stop = max(stop, water - terms.trail)
    raise ValueError("FINE_HORIZON")
