"""Causal funded replay shared by the historical reports and weekly receipts."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
from types import SimpleNamespace
from market_scope import PRODUCTS, prior, require, costs
from specialized_rules import studies
from swing_book import Priced, summary

CASES = (*prior.CASES, "flat")
TRACK = ("base", "stress", "delay", "combined")
CAPITAL = prior.START
NONE = "unavailable"


def path_key(case):
    require(case in CASES, "UNKNOWN_EXECUTION")
    if case == "combined":
        return "delay"
    return case if case in ("shorter", "longer", "reverse", "flat", "delay") else "base"


def price(leg, case):
    """Charge separate round trips. Weekly open contracts have no closing charges."""
    stress = case in ("stress", "combined")
    two = stress or case == "double"
    a = b = c = d = 0
    for op, cl, op2, cl2, tick, last, shock in leg.costs:
        scale = shock if stress else 1
        a += (op2 if two else op) * scale
        b += (cl2 if two else cl) * scale
        c += tick * (1 + two)
        d += last * (1 + two)
    x = [sum(mark) for mark in leg.marks]
    x[0] -= a + c
    x[-1] -= b + d
    penalty = max(0, sum(x)) if case == "thin" and leg.thin else 0
    x[-1] -= penalty
    return Priced(a, b, c, d, penalty, sum(x), x)


@dataclass
class Record:
    key: str
    side: int
    products: tuple
    months: tuple
    begin: int
    end: int
    before: int
    cap: int
    risk: int
    reserve: int
    leg: SimpleNamespace
    priced: Priced
    micro: list | None


@dataclass
class Account:
    days: list
    net: list
    orders: list = field(default_factory=list)
    cash: int = CAPITAL
    stages: Counter = field(default_factory=Counter)
    incomplete: bool = False

    @cached_property
    def metric(self):
        require(bool(self.days) and sum(self.stages.values()) == len(self.days), "CENSUS")
        closed = [t for t in self.orders if t.leg.reason != "open"]
        require(len(closed) == len(self.orders), "INCOMPLETE_METRIC")
        # Prior fixed screen uses the aggregate per-trading-day mark, including idle days.
        converted = []
        for t in closed:
            leg = SimpleNamespace(**{**vars(t.leg), "marks": list(map(sum, t.leg.marks))})
            converted.append(SimpleNamespace(**{**vars(t), "leg": leg}))
        result = summary(
            SimpleNamespace(days=self.days, net=self.net, orders=converted, cash=self.cash, stages=self.stages)
        )
        result.update(
            incomplete=self.incomplete,
            overnight_trades=sum(t.end > t.begin for t in closed),
            legs=sum(len(t.months) for t in closed),
            excess=sum(max(0, -t.priced.net - t.cap) for t in closed),
        )
        return result


def operate(series, p, key, scope="budget", case="base", weekly=False):
    """Use only the committed policy for a year or one fixed rule. No same-day re-entry."""
    require(scope in prior.SCOPES and case in CASES and p in PRODUCTS, "RUN_SHAPE")
    variant = path_key(case)
    days = [r["day"] for r in series]
    require(days == sorted(set(days)), "UNORDERED_DAYS")
    book = Account(days, [0] * len(days))
    count = book.stages
    busy = -1
    for i, row in enumerate(series):
        if book.incomplete:
            count["halted"] += 1
            continue
        if i <= busy:
            count["occupied"] += 1
            continue
        selected = key.get(row["day"][:4]) if isinstance(key, dict) else key
        if not selected:
            count["cash"] += 1
            continue
        event = row["events"].get(p, {}).get(selected)
        if not event:
            count[NONE if event is None else "idle"] += 1
            continue
        flip = case == "reverse"
        side = event["side"] * (-1 if flip else 1)
        cap = prior.limit(book.cash)
        risk = event["reverse_risk" if flip else "risk"]
        reserve = event["reverse_reserve" if flip else "reserve"]
        if scope == "budget" and risk > cap:
            count["budget"] += 1
            continue
        if reserve > book.cash:
            count["capital"] += 1
            continue
        # Outcome access strictly after admission. Never use realized trading losses to size the entry.
        result = event["paths"][variant]
        if isinstance(result, str):
            require(result in ("empty", "band", "unresolved"), "OUTCOME")
            count[result] += 1
            if result == "unresolved":
                require(not weekly, "UNMARKABLE")
                book.incomplete = True
            continue
        leg = SimpleNamespace(**result)
        priced = price(leg, case)
        busy = i + len(priced.pnl) - 1
        require(i <= busy < len(days) and days[busy] == leg.through, "MISSING_TRADING_DATE")
        require(days[i][:4] == days[busy][:4] and leg.start <= leg.end, "CROSSING_DATE")
        require(leg.reason != "open" or (weekly and busy == len(days) - 1), "PENDING")
        require(not book.orders or book.orders[-1].leg.end < leg.start, "OVERLAP")
        require(len(leg.costs) == len(event["products"]) == len(event["months"]) in (1, 2), "MISSING_LEG")
        require(all(len(r) == len(leg.costs) for r in leg.marks), "PAIR_CASH")
        require(all(t[-1] == costs(u)[2] for t, u in zip(leg.costs, event["products"], strict=True)), "FEE_SCALE")
        book.net[i : busy + 1] = priced.pnl
        book.orders.append(
            Record(
                selected,
                side,
                tuple(event["products"]),
                tuple(event["months"]),
                i,
                busy,
                book.cash,
                cap,
                risk,
                reserve,
                leg,
                priced,
                event.get("micro"),
            )
        )
        book.cash += priced.net
        count["trades"] += 1
    require(book.cash == CAPITAL + sum(book.net) and sum(count.values()) == len(days), "BALANCE")
    return book


def track(series):
    out = {}
    for p in PRODUCTS:
        for study in studies(p, True):
            tag = p + "/" + study.key
            out[tag] = {}
            signals = sum(bool(d["events"].get(p, {}).get(study.key)) for d in series)
            for case in TRACK:
                a = operate(series, p, study.key, case=case, weekly=True)
                opened = [t for t in a.orders if t.leg.reason == "open"]
                closed = [t for t in a.orders if t.leg.reason != "open"]
                realized = sum(t.priced.net for t in closed)
                mark = sum(t.priced.net for t in opened)
                require(len(opened) <= 1 and realized + mark == a.cash - CAPITAL, "WEEKLY_BALANCE")
                fee = sum(t.priced.fee_in + t.priced.fee_out for t in a.orders)
                slip = sum(t.priced.slip_in + t.priced.slip_out for t in a.orders)
                seen = sum(a.stages[j] for j in ("budget", "capital", "empty", "band", "trades"))
                require(seen <= signals and a.stages["trades"] == len(a.orders), "WEEKLY_COUNT")
                peak = value = drawdown = 0
                for change in a.net:
                    value += change
                    peak = max(peak, value)
                    drawdown = max(drawdown, peak - value)
                largest = sorted((t.priced.net for t in closed if t.priced.net > 0), reverse=True)
                out[tag][case] = dict(
                    net=a.cash - CAPITAL,
                    closed=len(closed),
                    realized=realized,
                    mark=mark,
                    wins=sum(t.priced.net > 0 for t in closed),
                    fee=fee,
                    slip=slip,
                    costs=fee + slip,
                    dd=drawdown,
                    ex3=realized - sum(largest[:3]),
                    signals=signals,
                    occupied_signals=signals - seen,
                    opened=len(a.orders),
                    band=a.stages["band"],
                    empty=a.stages["empty"],
                    capital=a.stages["capital"],
                    open_from=a.days[opened[0].begin] if opened else None,
                    gap=sum(t.leg.gap for t in closed),
                    breach=sum(-t.priced.net > t.cap for t in closed),
                    budget=a.stages["budget"],
                    idle=a.stages["idle"],
                    occupied=a.stages["occupied"],
                    unavailable=a.stages[NONE],
                    days=len(series),
                )
    return out
