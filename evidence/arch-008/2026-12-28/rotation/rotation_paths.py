"""Single-lot replay after a dated signal. Quotes are ephemeral. All currency is integer fen."""

from __future__ import annotations
from dataclasses import replace

from rotation_rules import CU, entry, market, prior, require
from spread_signals import terms
from spread_paths import traded, alternative
from fine_ledger import settlement, touch


def replay(x, tape, i, k, age, minute, *, quarter=False, trace=False):
    """Intraday adverse touch has priority. Exit on the OLD delivery when the main changes."""
    (p,) = k.products
    (s,) = k.symbols
    (side,) = k.dirs
    first = market.minute(x.days[i], minute)

    def bars(index):
        if quarter:
            return [v for v in x.bars.get((index, p, s), ()) if v[6] > 0]
        return tape.get((index, p, s), {}).values()

    opening = next((v for v in bars(i) if v[0] == first), None)
    if not opening:
        return "empty"
    op = opening[2]
    if abs(op - k.refs[0]) > k.bands[0]:
        return "band"
    fee, rate, shock = market.costs(p)
    multiplier = side * fee.mult
    peak = basis = op
    water = side * op
    stop = water - k.distance
    worst = 0
    marks = []
    readings = []
    for j in range(i, min(i + age + 1, len(x.days))):
        day = x.days[j]
        require(stop % market.grid(p, day) == 0, "STOP_GRID")
        due = "roll" if x.primary(j, p) != s else "time" if j == i + age else ""
        cutoff = market.minute(day, 885) if j in x.final else None
        last = None
        diary = []
        for row in bars(j):
            stamp = row[0]
            if stamp < first:
                continue
            require(row[6] > 0, "NO_VOLUME")
            clock = due or ("cut" if cutoff is not None and stamp >= cutoff else "")
            low = side * row[4 if side > 0 else 3]
            high = side * row[3 if side > 0 else 4]
            action = touch(low, high, row[2] * side, stop, None, clock)
            if action:
                signed, reason, gap, _ = action
                price = signed * side
            else:
                price = row[5]
            value = (price - op) * multiplier
            if trace:
                if not diary:
                    diary = [stamp, value, stamp, value, stamp]
                if value < diary[1]:
                    diary[:2] = [stamp, value]
                if value > diary[3]:
                    diary[2:4] = [stamp, value]
                diary[-1] = stamp
            if action:
                marks.append([(price - basis) * multiplier])
                require(len(marks) == j - i + 1 and sum(t[0] for t in marks) == value, "MARKING")
                out = dict(
                    start=first,
                    end=stamp,
                    through=day,
                    reason=reason,
                    marks=marks,
                    margin=prior.ceil(max(peak, price) * rate * fee.mult, 10000),
                    worst=min(worst, value),
                    gap=gap,
                    thin=int(any(t[6] < 5 or t[3] == t[4] for t in (opening, row))),
                    tie=0,
                    costs=[[*settlement(p, x.days, i, j, op, price, side), shock]],
                )
                if trace:
                    out["trace"] = [*readings, diary]
                return out
            last = price
            peak = max(peak, row[3])
            worst = min(worst, (low - side * op) * fee.mult)
        if last is None or due or cutoff is not None:
            return "unresolved"
        marks.append([(last - basis) * multiplier])
        basis = last
        water = max(water, side * basis)
        stop = max(stop, water - k.trail)
        if trace:
            readings.append(diary)
    raise ValueError("SHORT_REPLAY")


def asof_terms(a, side, cut, rows):
    """Reprice the admission band and upper fee/margin reserve at confirmation, never at entry."""
    if cut != 600:
        base = a.am[0][0] - 540
        confirmed = next(t for t in rows if t[0] + 15 == base + cut)
        require(confirmed[6] > 0 and 600 < cut <= 690, "BAD_CONFIRMATION")
        a = replace(a, am=(*a.am, confirmed))
    return terms(a, None, side)


def propose(x, tape, i, a, rows, signal, stats):
    side, cut, age = signal
    k = asof_terms(a, side, cut, rows)
    first, second = entry(cut), entry(cut, 1)
    require(first >= cut + 15 and second > first, "NO_SAME_BAR")
    reverse = k._replace(dirs=(-side,))
    paths = {}
    for tag, setup, period, when in (
        ("base", k, age, first),
        ("delay", k, age, second),
        ("shorter", k, age * 3 // 4, first),
        ("longer", k, age * 5 // 4, first),
        ("reverse", reverse, age, first),
        ("quarter", k, age, first),
    ):
        value = replay(x, tape, i, setup, period, when, quarter=tag == "quarter", trace=tag == "base")
        if first == 630 and tag in ("base", "quarter"):
            expected = alternative(x, i, k, age) if tag == "quarter" else traded(x, tape, i, k, age, 0, True)
            require(value == expected, "MARK_COMPARISON")
            stats["path_reconciled"] += 1
        paths[tag] = value
    if a.p == CU:
        for shift in (5, 10):
            paths["plus" + str(shift)] = replay(x, tape, i, k, age, first + shift)
    return dict(
        products=[a.p], months=[a.symbol], side=side, cut=cut, age=age, risk=k.risk, reserve=k.reserve, paths=paths
    )
