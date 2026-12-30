"""One funded product account at a time. Replay reads causal votes before any selected outcome."""

from __future__ import annotations
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from math import sqrt
from typing import NamedTuple

from swing_base import START, HOLDS, CASES, SCOPES, require, costs, limit, src
from swing_paths import Result, event_id
from swing_rules import RULES, POOLS, signals

FIXED = {f"{s}_{h}": (h, d) for s, d in (("long", 1), ("short", -1)) for h in HOLDS}


class Frame(NamedTuple):
    date: str
    year: int
    symbol: str
    side: dict
    checks: dict
    paths: dict
    ready: bool


def decode(p, row):
    day, symbol, fields, checks, paths = row
    return Frame(day, int(day[:4]), symbol, signals(p, fields), checks, paths, fields is not None)


def stamp(minutes):
    dt = src.EPOCH + timedelta(days=minutes // 1440)
    return f"{dt.isoformat()} {minutes % 1440 // 60:02d}:{minutes % 60:02d}"


class Priced(NamedTuple):
    fee_in: int
    fee_out: int
    slip_in: int
    slip_out: int
    penalty: int
    net: int
    pnl: list


def price(p, leg, case):
    """The initial mark pays the opening costs, the final mark pays the closing costs."""
    require(case in CASES and leg.marks, "EMPTY_LEG")
    shock = case in ("stress", "combined")
    two = shock or case == "double"
    scale = costs(p)[2] if shock else 1
    k = 2 if two else 1
    a = scale * (leg.opening2 if two else leg.opening)
    b = scale * (leg.closing2 if two else leg.closing)
    c = leg.in_tick * k
    d = leg.out_tick * k
    x = list(leg.marks)
    x[0] -= a + c
    x[-1] -= b + d
    penalty = max(0, sum(x)) if case == "thin" and leg.thin else 0
    x[-1] -= penalty
    net = sum(x)
    require(net == sum(leg.marks) - a - b - c - d - penalty, "PRICE")
    return Priced(a, b, c, d, penalty, net, x)


class Fill(NamedTuple):
    rule: str
    side: int
    month: str
    begin: int
    end: int
    before: int
    cap: int
    risk: int
    reserved: int
    leg: Result
    priced: Priced


@dataclass
class Account:
    product: str
    scope: str
    case: str
    days: list
    net: list
    cash: int = START
    orders: list = field(default_factory=list)
    stages: Counter = field(default_factory=Counter)

    def slice(self, end):
        """End is always a complete calendar year. Never select from a partially known holding."""
        n = sum(d[:4] <= str(end) for d in self.days)
        require(
            n and self.days[n - 1].startswith(str(end)) and (n == len(self.days) or self.days[n][:4] > str(end)),
            "BOUNDARY",
        )
        orders = [t for t in self.orders if t.begin < n]
        require(all(t.end < n for t in orders), "CROSS_SPLIT")
        return Account(
            self.product, self.scope, self.case, self.days[:n], self.net[:n], START + sum(self.net[:n]), orders
        )


def agreement(side):
    balance = sum(side.values())
    if abs(balance) < 3:
        return "wave", 0
    d = 1 if balance > 0 else -1
    counts = Counter(RULES[q][0] for q, x in side.items() if x == d)
    if len(counts) < 2:
        return "wave", 0
    return max(("wave", "rider", "short"), key=lambda h: counts[h]), d


def opening(p, record, key):
    if key == "consensus":
        return agreement(record.side)
    if key in FIXED:
        return FIXED[key]
    require(key in POOLS[p], "UNREGISTERED")
    return RULES[key][0], record.side.get(key, 0)


def operate(p, frames, policy, scope, case="base"):
    """A policy may be fixed or a calendar of choices frozen at each previous year-end."""
    require(scope in SCOPES and case in CASES, "UNDEFINED_CASE")
    days = [r.date for r in frames]
    account = Account(p, scope, case, days, [0] * len(days))
    stages = account.stages
    variant = case if case in ("delay", "shorter", "longer") else "delay" if case == "combined" else "base"
    busy = -1
    for i, record in enumerate(frames):
        if i <= busy:
            stages["occupied"] += 1
            continue
        key = policy.get(record.year) if isinstance(policy, dict) else policy
        if not key:
            stages["cash"] += 1
            continue
        if not record.ready:
            stages["unavailable"] += 1
            continue
        horizon, side = opening(p, record, key)
        if not side:
            stages["idle"] += 1
            continue
        if case == "reverse":
            side = -side
        risk, reserve = record.checks[horizon]
        cap = limit(account.cash)
        if scope == "budget" and risk > cap:
            stages["budget"] += 1
            continue
        if reserve > account.cash:
            stages["capital"] += 1
            continue
        # Path access is deliberately downstream of all decision and risk checks.
        outcome = record.paths[event_id(horizon, side, variant)]
        if isinstance(outcome, str):
            require(outcome in ("band", "empty"), "BAD_EXIT")
            stages[outcome] += 1
            continue
        leg = Result(*outcome)
        priced = price(p, leg, case)
        busy = i + len(leg.marks) - 1
        require(busy < len(frames) and record.year == frames[busy].year, "YEAR_END_POSITION")
        changed = frames[busy].symbol != record.symbol
        require(all(frames[t].symbol == record.symbol for t in range(i, busy)), "HELD_ACROSS_CHANGE")
        require(leg.reason in ("roll", "stop", "target") if changed else leg.reason != "roll", "BAD_MONTH_END")
        require(
            leg.start_minute <= leg.end_minute and leg.reason in ("target", "stop", "time", "roll", "cut"),
            "BAD_EXECUTION",
        )
        require(not account.orders or account.orders[-1].leg.end_minute < leg.start_minute, "OVERLAPPING")
        if scope == "budget":
            require(priced.net >= -cap or leg.gap, "UNEXPLAINED_BREACH")
        account.net[i : busy + 1] = priced.pnl
        account.orders.append(Fill(key, side, record.symbol, i, busy, account.cash, cap, risk, reserve, leg, priced))
        account.cash += priced.net
        stages["trades"] += 1
    require(sum(stages.values()) == len(frames) and account.cash == START + sum(account.net), "CASH_OR_STAGE")
    return account


def score(x):
    """Daily mean divided by population standard deviation. Cash-only series rank last."""
    n = len(x)
    total = sum(x)
    v = n * sum(z * z for z in x) - total * total
    return total / sqrt(v) if v > 0 else 0.0


def summary(b):
    n = len(b.days)
    require(n and n == len(b.net), "BAD_DATES")
    years = Counter()
    halves = Counter()
    trades_y = Counter()
    high = value = START
    dd = 0
    pct = 0.0
    trough = None
    for day, change in zip(b.days, b.net, strict=True):
        value += change
        high = max(high, value)
        if high - value > dd:
            dd = high - value
            trough = day
        pct = max(pct, (high - value) / high)
        y = day[:4]
        years[y] += change
        halves[y + ("H1" if day[5:7] <= "06" else "H2")] += change
        trades_y[y] += 0
    t = b.orders
    pnl = [r.priced.net for r in t]
    gross = sum(sum(r.leg.marks) for r in t)
    fee = sum(r.priced.fee_in + r.priced.fee_out for r in t)
    slip = sum(r.priced.slip_in + r.priced.slip_out for r in t)
    penalty = sum(r.priced.penalty for r in t)
    wins = sorted((v for v in pnl if v > 0), reverse=True)
    loss = -sum(min(0, v) for v in pnl)
    net = value - START
    require(net == sum(pnl) == gross - fee - slip - penalty == b.cash - START, "MARK_DIFF")
    peak = margin_risk = entered = breach = days = gap = long = held = 0
    for r in t:
        trades_y[b.days[r.begin][:4]] += 1
        held += r.end - r.begin
        long += int(r.side > 0)
        days += r.end - r.begin + 1
        peak = max(peak, r.leg.margin)
        floor = cash = r.before
        for delta in r.priced.pnl:
            cash += delta
            floor = min(floor, cash)
        margin_risk += int(r.leg.margin > floor)
        entered += int(r.risk > r.cap)
        breach += int(-r.priced.net > r.cap)
        gap += r.leg.gap
    return dict(
        first=b.days[0],
        last=b.days[-1],
        n=n,
        annual=dict(years),
        halves=dict(halves),
        counts=dict(trades_y),
        trades=len(t),
        long=long,
        wins=len(wins),
        winrate=round(100 * len(wins) / len(t), 4) if t else None,
        factor=round(sum(wins) / loss, 6) if loss else None,
        net=net,
        gross=gross,
        fee=fee,
        slip=slip,
        penalty=penalty,
        positive=sum(wins),
        negative=loss,
        dd=dd,
        dd_pct=round(pct * 100, 6),
        trough=trough,
        pct=round(100 * net / START, 6),
        worst=min(pnl, default=0),
        best=max(pnl, default=0),
        ex1=net - sum(wins[:1]),
        ex3=net - sum(wins[:3]),
        score=round(score(b.net), 10),
        overnights=held,
        exposed=days,
        peak_margin=peak,
        margin_call=margin_risk,
        over_cap=entered,
        breach=breach,
        gaps=gap,
        ties=sum(r.leg.tie for r in t),
        thin=sum(r.leg.thin for r in t),
        exits=dict(Counter(r.leg.reason for r in t)),
        stages=dict(b.stages),
    )
