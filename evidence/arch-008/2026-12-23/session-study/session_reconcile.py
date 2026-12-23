"""Re-evaluate every paid execution independently from the retained fill adjustments (fen)."""

from __future__ import annotations
from collections import Counter
from session_source import grid, costs, prior, require


def tariff(p, d, e, side, gross, charges):
    """Require that all four charges could arise at a common entry consistent with this exact gross delta."""
    contract, _, shock = costs(p)
    mult = contract.mult
    op, cl, op2, cl2, a, b, scale = charges
    opening = contract.start
    closing = contract.old
    require(contract.today[0] == contract.old[0] == opening[0] and side in (1, -1), "TARIFF_UNITS")
    if d == e and contract.today[1] > closing[1]:
        closing = contract.today
    require((a, b, scale) == (grid(p, d) * mult, grid(p, e) * mult, shock) and gross % mult == 0, "SLIP_TERMS")
    if opening[0] == "CNY_PER_LOT":
        require(op == op2 == opening[1] and cl == cl2 == closing[1], "FIXED_RATE")
        return
    # For ceil(notional * the rate / 100000), a charge restricts the unadjusted opening notional
    # to an integer interval. Intersect entry and exit intervals and require a valid grid point.
    require(opening[0] == "NOTIONAL_RATE" and a == b and gross % a == 0, "VARIABLE_GRID")
    lower = 1
    upper = 10**18
    for k, pair in enumerate(((op, cl), (op2, cl2)), 1):
        for paid, rate, offset in ((pair[0], opening[1], k * side * a), (pair[1], closing[1], side * (gross - k * b))):
            lower = max(lower, (paid - 1) * 100000 // rate + 1 - offset)
            upper = min(upper, paid * 100000 // rate - offset)
    require(((lower + a - 1) // a) * a <= upper, "VARIABLE_RATE")


def account(p, case, book):
    day = [0] * len(book.days)
    stats = Counter()
    cash = prior.START
    previous = -1
    require(not book.incomplete, "UNRESOLVED_BOOK")
    for r in book.orders:
        require(
            previous < r.begin <= r.end and r.before == cash and r.cap == min(100_000, cash // 1000), "TRADE_OVERLAP"
        )
        require(
            0 < r.risk <= r.cap
            and 0 < r.reserve <= cash
            and len(r.products) == 1
            and (p is None or r.products == (p,)),
            "RISK_RECONCILIATION",
        )
        previous = r.end
        leg = r.leg
        gross = sum(m[0] for m in leg.marks)
        charges = leg.costs[0]
        tariff(r.products[0], book.days[r.begin], book.days[r.end], r.side, gross, charges)
        op, cl, op2, cl2, a, b, shock = charges
        stressed = case in ("stress", "combined")
        twice = stressed or case == "double"
        fees = shock if stressed else 1
        entry_fee = fees * (op2 if twice else op)
        exit_fee = fees * (cl2 if twice else cl)
        entry_slip = a * (2 if twice else 1)
        exit_slip = b * (2 if twice else 1)
        net = gross - entry_fee - exit_fee - entry_slip - exit_slip
        haircut = max(net, 0) if case == "thin" and leg.thin else 0
        require(
            (entry_fee, exit_fee, entry_slip, exit_slip, haircut, net - haircut) == tuple(r.priced[:6]), "FILL_CHARGES"
        )
        for n, row in enumerate(leg.marks, r.begin):
            day[n] += row[0]
        day[r.begin] -= entry_fee + entry_slip
        day[r.end] -= exit_fee + exit_slip + haircut
        require(day[r.begin : r.end + 1] == r.priced.pnl, "DAILY_CHARGES")
        cash += net - haircut
        stats.update(
            executions=1,
            fee=entry_fee + exit_fee,
            slippage=entry_slip + exit_slip,
            gross=gross,
            penalty=haircut,
            net=net - haircut,
            overnight=int(r.end > r.begin),
            exceeded=int(haircut - net > r.cap),
        )
    require(day == book.net and sum(day) == stats["net"] == cash - prior.START == book.cash - prior.START, "FINAL_NAV")
    value = top = draw = 0
    for flow in day:
        value += flow
        top = max(top, value)
        draw = max(draw, top - value)
    m = book.metric
    require(
        (draw, stats["net"], stats["exceeded"], stats["overnight"])
        == (m["dd"], m["net"], m["breach"], m["overnight_trades"]),
        "FINAL_DD",
    )
    return stats
