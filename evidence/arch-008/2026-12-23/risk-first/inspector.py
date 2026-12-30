"""Reconcile completed ledgers with receipt data and independently apply account limits."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, ROUND_FLOOR
from riskbase import src, require, POOLS, NAMES, SLOTS
from ledger import CASES, half


def audit(book, table, only=None, assignment=None):
    if book.broken:
        return dict(paths=1, interrupted=1)
    case = book.case
    config = CASES[case]

    def shift(ts):
        return (int(ts[:2]) * 60 + int(ts[3:]) - 1260) % 1440

    pending = Counter()
    ordered = defaultdict(list)
    for day in book.daily:
        for p, seq in table.items():
            item = seq.get(day)
            if item is not None:
                require(item.product == p, "DAY_IDENTITY")
                for key in POOLS[p]:
                    if only and only != key:
                        continue
                    if assignment is not None and key != assignment[half(day)]:
                        continue
                    ordered[day].append((shift(SLOTS[key]), list(NAMES).index(p), key, item))
    expected = iter(book.deals)
    balance = book.start
    fills = 0
    for day, net in book.daily.items():
        initial = balance
        until = -1
        taken = set()
        for start, _, key, row in sorted(ordered[day]):
            p = row.product
            pending["scheduled"] += 1
            signal = row.events.get(key)
            if not signal:
                pending["data"] += 1
                continue
            side, gate = signal.scores[{80: 0, 100: 1, 120: 2}[config.scale]]
            if not side:
                pending["silent"] += 1
                continue
            pending["raw"] += 1
            if case != "unfiltered" and not gate:
                pending["veto"] += 1
                continue
            if p in taken:
                pending["already"] += 1
                continue
            if until >= start:
                pending["occupied"] += 1
                continue
            req = signal.reverse if case == "reverse" else signal.primary
            eq = Decimal(balance)
            head = min(Decimal(initial) * Decimal("0.01"), Decimal(1000000)) - max(0, initial - balance)
            cap = int(
                max(
                    0, min(head, eq * Decimal("0.001"), Decimal(99866 if case == "snapshot" else 100000))
                ).to_integral_value(rounding=ROUND_FLOOR)
            )
            if req.gate.risk > cap:
                pending["risk"] += 1
                continue
            if req.gate.capital > balance or req.gate.margin > 100000000:
                pending["funds"] += 1
                continue
            if req.gate.reward <= 0:
                pending["reward"] += 1
                continue
            pending["submitted"] += 1
            until = start + config.delay
            plan = req.paths[1 if config.delay == 5 else 0]
            if isinstance(plan, str):
                require(plan != "no_exit", "OMITTED_LOSS")
                pending[plan] += 1
                continue
            t = next(expected)
            require(
                (t.date, t.product, t.symbol, t.code, t.side)
                == (day, p, row.symbol, key, side * (-1 if case == "reverse" else 1)),
                "ENTRY_IDENTITY",
            )
            require(
                t.before == balance
                and t.cap == cap
                and t.reserve == req.gate.risk
                and t.entry_risk == plan.risk <= t.reserve <= cap
                and t.margin == plan.margin <= req.gate.margin
                and t.capital == req.gate.capital <= balance,
                "LIMITS",
            )
            # Check timing independently in actual local clock minutes. Night trades may span weekends.
            hh, mm = map(int, SLOTS[key].split(":"))
            elapsed = hh * 60 + mm + plan.end
            exit_local = elapsed % 1440
            next_slot = exit_local - 1260 if exit_local >= 1260 else exit_local + 180
            require(
                next_slot >= until and next_slot <= 1077 and t.delay == config.delay and t.end == plan.end, "DURATION"
            )
            until = next_slot
            if plan.kind == "time":
                require(895 <= exit_local <= 897, "MISSING_DEADLINE")
            if plan.kind == "target":
                require(plan.gross > 0, "TARGET_LOSS")
            if plan.kind == "stop":
                require(plan.gross < 0, "STOP_GAIN")
            factor = 1
            if case in ("stress", "combined"):
                factor = 4 if p == "DCE.i" else 2
            double = case in ("stress", "combined", "double")
            fees = (plan.project if case == "project" else plan.fee2 if double else plan.fee) * factor
            slippage = plan.slip * (1 + int(double))
            delta = plan.gross - fees - slippage
            if case == "thin" and plan.thin:
                delta = min(0, delta)
            require(
                (t.gross, t.fee, t.slip, t.net, t.kind) == (plan.gross, fees, slippage, delta, plan.kind)
                and t.gross - t.fee - t.slip - t.adjustment == delta,
                "RECONCILE_FEES",
            )
            taken.add(p)
            balance += delta
            fills += 1
            pending["filled"] += 1
        require(balance - initial == net, "DAY_CASH")
    require(next(expected, None) is None and balance == book.cash and pending == book.stages, "ENDING_CASH_OR_TALLIES")
    return dict(paths=1, interrupted=0, days=len(book.daily), closed=fills, decisions=pending["scheduled"])


def mapped(table):
    return {p: {d.date: d for d in seq} for p, seq in table.items()}


def prior_equivalence(table):
    """Identify successive contracts and verify no due-month exposure."""
    total = Counter()
    changes = []
    for p, seq in table.items():
        previous = None
        for row in seq:
            require(src.exact(p, row.symbol), "DELIVERY_ONLY")
            current = date.fromisoformat(row.date)
            left = row.symbol[len(p) :]
            months = (int(left[:-2]) - current.year) % (10 ** (len(left) - 2)) * 12 + int(left[-2:]) - current.month
            require(1 <= months <= 36, "DUE_MONTH")
            if previous and row.symbol != previous:
                total[p] += 1
                changes.append([row.date, p, previous, row.symbol])
            previous = row.symbol
    return sorted(changes)
