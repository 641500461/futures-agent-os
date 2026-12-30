"""One PP reservation, one or two indivisible lots. Mark each exit on its actual trading date."""

from __future__ import annotations

from collections import Counter
from itertools import accumulate, zip_longest
from types import SimpleNamespace as Box

from reg_rules import TIERS, CAP, START, CASES, DAYS, FIRST, PP, require
from reg_book import LONGS
from size_book import Account, Record, Priced, reprice
from protect_book import cost_and_path

METHODS = ("unit", "both2", "split", "both1")


def allocation(s, cash, method):
    require(method in METHODS and s.p == PP and (s.k in LONGS or s.k == "AV"), "PP_ONLY")
    seed = min(max(0, cash), START)
    cap = seed * TIERS[PP] // 1_000_000
    room = min(cap, seed * CAP // 1_000_000)
    if s.risk > room:
        return cap, 0, "budget"
    if s.reserve > cash:
        return cap, 0, "capital"
    second = (
        method != "unit"
        and s.k in LONGS
        and 2 * s.risk + 4 * s.tick <= room
        and 2 * s.reserve + 4 * s.tick <= min(cash, seed // 10)
    )
    return cap, 1 + int(second), "attempt"


def costs(s, qty):
    require(qty in (1, 2), "INTEGER_LOTS")
    return tuple(n * qty + 4 * (qty - 1) * s.tick for n in (s.risk, s.reserve))


def choose(method, qty):
    if qty == 1:
        return ("runner",)
    require(qty == 2, "NO_FRACTION")
    return {"split": ("first", "runner"), "both1": ("first", "first"), "both2": ("runner", "runner")}[method]


def resolve(t, s, case, qty, method):
    if case in ("impact", "partial", "supp_delay"):
        path, fee = ("delay" if case == "supp_delay" and s.k in LONGS else "base"), "stress"
    else:
        path, fee = cost_and_path(case)
    raw = t.paths[s.key]
    if path == "through" and path not in raw:
        path = "base"
    if isinstance(raw[path], str):
        require(raw[path] in ("band", "empty"), "ENTRY")
        return raw[path]
    parts = []
    for index, name in enumerate(choose(method, qty)):
        piece = raw[path] if name == "runner" else t.first_lot[s.key][path]
        leg, c = reprice(s, piece, fee, 1, 1)
        require(leg.start == raw[path]["start"] and leg.end <= raw[path]["end"], "SHARED_OPEN")
        # The marginal lot pays an additional tick at both fills, even with staggered exits.
        if index:
            impact = 2 if case == "impact" else 1
            a, b = (q * impact for q in leg.costs[0][4:6])
            v = c.pnl.copy()
            v[0] -= a
            v[-1] -= b
            c = c._replace(slip_in=c.slip_in + a, slip_out=c.slip_out + b, pnl=v, net=sum(v))
        parts.append((name, leg, c))
    return combine(parts)


def combine(parts):
    _, end, _ = parts[-1]
    require(all(u.start == end.start and u.end <= end.end for _, u, c in parts), "CLOSE_ORDER")
    net = [sum(v) for v in zip_longest(*(c.pnl for _, u, c in parts), fillvalue=0)]
    marks = [list(v) for v in zip_longest(*([sum(row) for row in u.marks] for _, u, c in parts), fillvalue=0)]
    leg = Box(**vars(end))
    leg.marks = marks
    leg.margin = sum(u.margin for _, u, c in parts)
    leg.worst = sum(u.worst for _, u, c in parts)
    leg.gap = max(u.gap for _, u, c in parts)
    leg.tie = max(u.tie for _, u, c in parts)
    leg.thin = max(u.thin for _, u, c in parts)
    # Retain unit tick metadata. Fees and daily P&L come from the actual separate closes.
    priced = Priced(*(sum(c[j] for _, u, c in parts) for j in range(5)), sum(net), net)
    require(sum(map(sum, marks)) - sum(priced[:5]) == sum(net) == sum(c.net for _, u, c in parts), "TICKET")
    return leg, priced, parts


def execute(t, w, method, case, y=2021, *, last=None):
    require(case in CASES, "CASE")
    start = FIRST[y]
    stop = FIRST.get((last or 2026) + 1, len(DAYS))
    days = DAYS[start:stop]
    book = Account(days, [0] * len(days))
    blocked = -1
    flow = Counter()
    agenda = w.agenda(reverse=case == "reverse")
    for x in sorted(i for i in agenda if start <= i < stop):
        i = x - start
        # A slot reserved by an earlier order cannot be reused after a miss on this date.
        for s in agenda[x]:
            flow["signals"] += 1
            if i <= blocked:
                flow["held"] += 1
                continue
            cap, q, code = allocation(s, book.cash, method)
            if not q:
                flow[code] += 1
                continue
            blocked = i
            n = 1 if case == "partial" else q
            v = resolve(t, s, case, n, method)
            if isinstance(v, str):
                flow[v] += 1
                continue
            leg, paid, parts = v
            risk, hold = costs(s, n)
            blocked = i + len(paid.pnl) - 1
            require(blocked < len(days) and leg.through == days[blocked] and days[i][:4] == days[blocked][:4], "CLOSED")
            o = Record(s.k, s.side, (PP,), (s.month,), i, blocked, book.cash, cap, risk, hold, leg, paid, None)
            o.quantity, o.request, o.target, o.role, o.signal = n, q, q, "core", s
            o.parts = parts
            book.orders.append(o)
            flow["trades"] += 1
            for j, pnl in enumerate(paid.pnl, i):
                book.net[j] += pnl
            # No decision reads this cash until strictly after blocked, including the last exit date.
            book.cash += paid.net
    book.signals, book.held_signals, book.flow = flow["signals"], flow["held"], flow
    book.execution = case
    book.stages["trades"] = len(book.orders)
    book.stages["occupied"] = sum(o.end - o.begin for o in book.orders)
    book.stages["other"] = len(days) - sum(book.stages.values())
    book.shared = audit(book, method)
    return book


def audit(b, method):
    """Rebuild all debits and credits per fill, including the timing of each lot's charges."""
    require(sum(b.flow.values()) == 2 * b.signals, "ALL_SIGNALS")
    cash = list(accumulate(b.net, initial=START))
    delta = [0] * len(b.days)
    last = -1
    margin_days = excess = 0
    for o in b.orders:
        s = o.signal
        seed = min(cash[o.begin], START)
        require(last < o.begin and cash[o.begin] == o.before and o.before >= o.reserve, "CASH")
        require(o.cap == seed * TIERS[PP] // 1_000_000 and o.risk <= o.cap <= seed * CAP // 1_000_000, "RISK")
        require(o.quantity == len(o.parts) and (o.quantity == 1 or s.k in LONGS), "LOTS")
        require(o.quantity == 1 or o.reserve <= seed // 10, "MARGIN_LIMIT")
        require(o.risk == s.risk * o.quantity + 4 * s.tick * (o.quantity - 1), "IMPACT_BUDGET")
        require(o.reserve == s.reserve * o.quantity + 4 * s.tick * (o.quantity - 1), "IMPACT_RESERVE")
        require(tuple(k for k, _, _ in o.parts) == choose(method, o.quantity), "RULE")
        for idx, (name, u, v) in enumerate(o.parts):
            j = o.begin + len(u.marks) - 1
            require(b.days[j] == u.through and j <= o.end and u.start == o.leg.start, "FILL_DATES")
            ((a, h, a2, h2, tick, tick2, shock),) = u.costs
            stressed = b.execution in (
                "stress",
                "impact",
                "partial",
                "supp_delay",
                "combined",
                "plus5_stress",
                "plus10_stress",
                "through_stress",
            )
            two = stressed or b.execution == "double"
            times = shock if stressed else 1
            steps = 1 + int(two) + idx * (1 + int(b.execution == "impact"))
            expected = ((a2 if two else a) * times, (h2 if two else h) * times, steps * tick, steps * tick2)
            require(v[:4] == expected and sum(v.pnl) == v.net, "LEG_COST")
            for d, row in enumerate(u.marks, o.begin):
                delta[d] += sum(row)
            delta[o.begin] -= v.fee_in + v.slip_in
            delta[j] -= v.fee_out + v.slip_out + v.penalty
        last = o.end
        margin_days += sum(o.leg.margin > min(cash[j], cash[j + 1]) for j in range(o.begin, o.end + 1))
        excess += int(-o.priced.net > seed * CAP // 1_000_000)
    require(delta == b.net and sum(delta) + START == b.cash == cash[-1], "INDEPENDENT_LEDGER")
    return dict(
        active_dates=sum(o.end - o.begin + 1 for o in b.orders),
        concurrent_dates=0,
        peak_slots=int(bool(b.orders)),
        peak_risk=max((o.risk for o in b.orders), default=0),
        peak_reserve=max((o.reserve for o in b.orders), default=0),
        peak_margin_bound=max((o.leg.margin for o in b.orders), default=0),
        margin_days=margin_days,
        entry_cohorts=len(b.orders),
        cohort_over=excess,
        worst_cohort=max([0] + [-o.priced.net for o in b.orders]),
    )
