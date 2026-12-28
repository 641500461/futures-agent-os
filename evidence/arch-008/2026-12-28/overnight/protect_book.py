"""Causal single and multi-market books. Entries reserve risk in signal time, before opening fills are observable."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from itertools import accumulate
from types import SimpleNamespace

from protect_rules import (
    DAYS,
    IDEAS,
    PRODUCTS,
    CASES,
    BOOKS,
    TIERS,
    PRIMARY,
    tiers,
    prior,
    source,
    require,
)
from protect_source import history, unpack
from five_book import Panel, measure
from spread_account import scenario, identity
from cashbook import Account, Record, price

PAIR = "first2"
FIVE = "five"
POOLS = (PAIR, FIVE)
CHALLENGES = {f"{mode}_{fee}": (mode, fee) for mode in ("plus5", "plus10", "through") for fee in ("base", "stress")}
SCENARIOS = (*CASES, *CHALLENGES)
START = prior.START


@dataclass(frozen=True)
class Spec:
    group: str
    name: str
    rules: tuple
    slots: int
    tier: int
    opposite: bool = False

    def without(self, p):
        return replace(self, rules=tuple(t for t in self.rules if t[0] != p))


def panel(rows=None):
    if rows is None:
        rows = history()
    days = tuple(r["day"] for r in rows)
    require(days == DAYS[: len(rows)] and days, "SESSION_GRID")
    return Panel(days, {p: tuple(unpack(p, r["markets"][p]) for r in rows) for p in PRODUCTS})


def accounts():
    for p in PRODUCTS:
        for tier in tiers(p):
            for k in IDEAS[p]:
                yield Spec(p, identity(k, tier), ((p, k, tier),), 1, tier)
    for group in POOLS:
        group_size = 2 if group == PAIR else 5
        for tag, keys in BOOKS["lineups"].items():
            if group == PAIR and tag not in ("anchor", "both", "twoway"):
                continue
            for slot, (n, cap, hedge) in BOOKS["books"].items():
                if group == PAIR and slot not in ("one", "two"):
                    continue
                rules = tuple((p, k, TIERS[p]) for p, k in zip(PRODUCTS, keys, strict=True))[:group_size]
                require(all(k in IDEAS[p] for p, k, _ in rules), "MEMBERS")
                yield Spec(group, tag + "-" + slot, rules, n, cap, hedge)


SPECS = {(s.group, s.name): s for s in accounts()}
require(len(SPECS) == 89 and len(list(accounts())) == 89, "STUDY_COUNT")


def featured(p):
    return {PAIR: "both-two", FIVE: BOOKS["primary"]}[p] if p in POOLS else identity(PRIMARY[p], TIERS[p])


def cost_and_path(case):
    if case in CHALLENGES:
        return CHALLENGES[case]
    return scenario(case), case


def schedule(book, spec, proposals, active):
    """Each active position counts through its exit date. Do not inspect any proposed path."""
    total = source.budget(spec.tier, book.cash)
    risk = sum(t.risk for t in active)
    reserve = sum(t.reserve for t in active)
    occupied = {t.products[0] for t in active}
    sides = {t.side for t in active}
    result = []
    for p, k, tier, event, side in sorted(proposals, key=lambda row: (row[3]["cut"], row[3]["risk"], row[0])):
        cap = source.budget(tier, book.cash)
        if p in occupied or len(active) >= spec.slots:
            code = "held"
        elif event["risk"] > cap:
            code = "budget"
        elif event["reserve"] > book.cash:
            code = "capital"
        elif len(occupied) >= spec.slots:
            code = "competing"
        elif spec.opposite and side in sides:
            code = "direction"
        elif risk + event["risk"] > total:
            code = "joint"
        elif reserve + event["reserve"] > book.cash:
            code = "capital"
        else:
            risk += event["risk"]
            reserve += event["reserve"]
            sides.add(side)
            occupied.add(p)
            code = "attempt"
        result.append((p, k, event, side, code, cap))
    return result


def operate(x, spec, case, *, first=2021, journal=None):
    require(case in SCENARIOS and first in (2021, 2023), "STUDY_CASE")
    path, fee = cost_and_path(case)
    i0 = next(i for i, d in enumerate(x.days) if d[:4] >= str(first))
    days = x.days[i0:]
    b = Account(days, [0] * len(days))
    flow = Counter()
    active = []
    for i, d in enumerate(days):
        active = [t for t in active if t.end >= i]
        plans = []
        for p, k, tier in spec.rules:
            event = (x.signals[p][i + i0] or {}).get(k)
            if event:
                plans.append((p, k, tier, event, event["side"] * (-1 if case == "reverse" else 1)))
        flow["signals"] += len(plans)
        statuses = []
        for p, k, e, side, code, cap in schedule(b, spec, plans, active) if plans else ():
            if code == "attempt":
                use = "base" if path == "through" and "through" not in e["paths"] else path
                raw = e["paths"][use]
                if isinstance(raw, str):
                    require(raw in ("band", "empty"), "UNRESOLVED_POSITION")
                    code = raw
                else:
                    leg = SimpleNamespace(**raw)
                    priced = price(leg, fee)
                    end = i + len(priced.pnl) - 1
                    require(
                        i <= end < len(days) and days[end] == leg.through and leg.through[:4] == d[:4], "MARK_DATES"
                    )
                    require(e["products"] == [p] and len(e["months"]) == 1, "CONTRACT_KEY")
                    t = Record(
                        k,
                        side,
                        (p,),
                        tuple(e["months"]),
                        i,
                        end,
                        b.cash,
                        cap,
                        e["risk"],
                        e["reserve"],
                        leg,
                        priced,
                        None,
                    )
                    active.append(t)
                    b.orders.append(t)
                    for j, v in enumerate(priced.pnl, i):
                        b.net[j] += v
                    code = "trades"
            statuses.append(code)
            flow[code] += 1
            if journal is not None:
                journal.append((d, p, k, code, cap, e))
        if "trades" in statuses:
            stage = "trades"
        elif active:
            stage = "occupied"
        elif "band" in statuses or "empty" in statuses:
            stage = "band" if "band" in statuses else "empty"
        else:
            stage = "rejected" if plans else "idle"
        b.stages[stage] += 1
        b.cash += b.net[i]
    require(2 * flow["signals"] == sum(flow.values()) and flow["trades"] == len(b.orders), "COVER_PROPOSALS")
    b.signals, b.held_signals, b.flow = flow["signals"], flow["held"], flow
    b.shared = validate(b, spec, fee)
    return b


def postings(t, fee):
    """Reconstruct both expenses per side. Independent of cashbook.price."""
    ((a, z, c, d, u, v, shock),) = t.leg.costs
    stress = fee in ("combined", "stress")
    units = 2 if stress or fee == "double" else 1
    scale = shock if stress else 1
    prices = ((a if units == 1 else c) * scale, (z if units == 1 else d) * scale, u * units, v * units)
    q = t.priced
    require(prices == (q.fee_in, q.fee_out, q.slip_in, q.slip_out), "CHARGES")
    daily = list(map(sum, t.leg.marks))
    daily[0] -= prices[0] + prices[2]
    daily[-1] -= prices[1] + prices[3]
    penalty = max(0, sum(daily)) if fee == "thin" and t.leg.thin else 0
    daily[-1] -= penalty
    require(daily == q.pnl and sum(daily) == q.net and q.penalty == penalty, "REPRICED")
    return daily


def validate(b, spec, fee):
    """Audit joint funding at every new commitment. No retroactive financing or same-day reuse."""
    check = [0] * len(b.days)
    occupied = {}
    prefix = list(accumulate(b.net, initial=START))
    terms = {(p, k): tier for p, k, tier in spec.rules}
    for t in b.orders:
        (p,) = t.products
        require(
            t.before == prefix[t.begin] and t.risk <= t.cap == source.budget(terms[p, t.key], t.before), "PRIOR_EQUITY"
        )
        for i, value in enumerate(postings(t, fee), t.begin):
            check[i] += value
            occupied.setdefault(i, []).append(t)
    require(check == b.net and b.cash == prefix[-1] == START + sum(t.priced.net for t in b.orders), "CASH_SUM")
    peak_risk = peak_reserve = peak_margin = peak_slots = cohorts = cohort_over = worst_cohort = margin_days = 0
    for i, v in occupied.items():
        require(
            len(v) == len({t.products[0] for t in v}) <= spec.slots
            and (not spec.opposite or len({t.side for t in v}) == len(v)),
            "OVERLAP",
        )
        risk = sum(t.risk for t in v)
        reserve = sum(t.reserve for t in v)
        # Conservative bound. Peak margins of different lots can occur on different dates.
        margin = sum(t.leg.margin for t in v)
        peak_slots = max(peak_slots, len(v))
        peak_risk = max(risk, peak_risk)
        peak_reserve = max(reserve, peak_reserve)
        peak_margin = max(margin, peak_margin)
        margin_days += int(margin > min(prefix[i], prefix[i + 1]))
        if any(t.begin == i for t in v):
            cohorts += 1
            total = source.budget(spec.tier, prefix[i])
            require(risk <= total and reserve <= prefix[i], "POOL_ADMISSION")
            # Diagnostic only. Charge every overlapping ticket's final loss in full and ignore offsetting gains.
            loss = sum(max(0, -t.priced.net) for t in v)
            worst_cohort = max(worst_cohort, loss)
            cohort_over += int(loss > total)
    return dict(
        active_dates=len(occupied),
        concurrent_dates=sum(len(v) > 1 for v in occupied.values()),
        peak_slots=peak_slots,
        peak_risk=peak_risk,
        peak_reserve=peak_reserve,
        peak_margin_bound=peak_margin,
        margin_days=margin_days,
        entry_cohorts=cohorts,
        cohort_over=cohort_over,
        worst_cohort=worst_cohort,
    )


def summary(book, full=False):
    m = measure(book, full)
    m.update(book.shared)
    require(
        sum(m["annual"].values()) == sum(m["halves"].values()) == sum(book.net)
        and sum(m["counts"].values()) == m["trades"],
        "YEARS",
    )
    return m
