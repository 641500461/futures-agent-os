"""One common cash account. Every addition, reservation and posting is in integer fen."""

from __future__ import annotations

from collections import Counter
from itertools import accumulate
from types import SimpleNamespace

from size_rules import START, FIRST, DAYS, TIERS, CAP, CASES, ALL, GROUPS, require, ss
from cashbook import Account, Record, price
from protect_book import cost_and_path, source, summary
from swing_book import Priced

CAPPED = ("dynamic", "two", "three")


def costs(s, q):
    impact = 2 * (q - 1) * s.tick
    return (q * s.risk + impact, q * s.reserve + impact)


def desired(mode, core, base, room, slots, s):
    if mode == "one":
        return 1
    if mode == "reserve":
        return max(1, min(5, (base // 10 + 2 * s.tick) // (s.reserve + 2 * s.tick)))
    if mode in ("two", "three"):
        if not core:
            return 1
        # Additional headroom on marginal lots. Never expand the original cap.
        aim = base // (400 if mode == "two" else 600)
        return max(
            1,
            min(5, (aim + 4 * s.tick) // (s.risk + 4 * s.tick), (base // 10 + 2 * s.tick) // (s.reserve + 2 * s.tick)),
        )
    if mode == "risk":
        target = base // 1000
    elif mode == "dynamic":
        target = min(base // 400, room // max(1, 3 - slots)) if core else base // 2000
    else:
        raise ValueError("UNKNOWN_MODE")
    return max(1, min(5, (target + 2 * s.tick) // (s.risk + 2 * s.tick)))


def schedule(cash, mode, slots, events, active):
    """Commit all attempts in time order. Neither later prices nor same-day proceeds may finance the plan."""
    capital = max(0, min(cash, START))
    total = capital // 200
    remaining = total - sum(t.risk for t in active)
    free = cash - sum(t.reserve for t in active)
    extra = capital * 1500 // 1_000_000 - sum(t.risk for t in active if t.role != "core")
    used = {t.products[0] for t in active}
    plan = []
    for s in events:
        own = TIERS[s.p] * capital // 1_000_000
        supplemental = mode in CAPPED and s.role != "core"
        target = desired(mode, s.role == "core", capital, remaining, len(used), s)
        qty = risk = reserve = 0
        if s.p in used or len(active) >= slots:
            code = "held"
        elif s.risk > own:
            code = "budget"
        elif s.reserve > cash:
            code = "capital"
        elif len(used) >= slots:
            code = "competing"
        elif s.risk > remaining:
            code = "joint"
        elif s.reserve > free:
            code = "capital"
        elif (supplemental and s.risk > extra) or (mode in CAPPED and extra < 0):
            code = "sleeve"
        else:
            affordable = min(own, remaining, extra) if supplemental else min(own, remaining)
            qty = min(
                target,
                (affordable + 2 * s.tick) // (s.risk + 2 * s.tick),
                (free + 2 * s.tick) // (s.reserve + 2 * s.tick),
            )
            risk, reserve = costs(s, qty)
            if not (1 <= qty <= 5 and risk <= affordable and reserve <= free):
                raise ValueError("ORDER_BUDGET")
            remaining -= risk
            free -= reserve
            if supplemental:
                extra -= risk
            used.add(s.p)
            code = "attempt"
        plan.append((s, code, own, qty, target, risk, reserve))
    return plan


def reprice(s, raw, fee, n, impact):
    """Multiply one-contract paths only after allocation. Do not multiply the order count."""
    if isinstance(raw, str):
        require(raw in ("empty", "band"), "UNRESOLVED")
        return raw
    leg = SimpleNamespace(**raw)
    c = price(leg, "base" if fee == "thin" else fee)
    (charges,) = leg.costs
    require(
        charges[4] == s.tick
        and leg.start > ss.minute(DAYS[s.i], s.cut)
        and leg.through == DAYS[s.i + len(c.pnl) - 1]
        and leg.through[:4] == DAYS[s.i][:4],
        "DATED_PATH",
    )
    if s.role == "day":
        require(len(c.pnl) == 1, "FLAT")
    if s.role != "core":
        # Session archive lacks the intrabar extrema. Lower bound using the original stop
        # plus fee allowance, or a larger observed gap loss. Never credit this as observed.
        leg.worst = min(-s.risk + 4 * s.tick, sum(c.pnl) + sum(c[:4]))
    if n > 1:
        leg.marks = [[v * n for v in row] for row in leg.marks]
        leg.margin *= n
        leg.worst *= n
    a, b, u, v = (k * n for k in c[:4])
    more = (n - 1) * impact
    pnl = [d * n for d in c.pnl]
    pnl[0] -= more * charges[4]
    pnl[-1] -= more * charges[5]
    penalty = max(0, sum(pnl)) if fee == "thin" and leg.thin else 0
    pnl[-1] -= penalty
    paid = Priced(a, b, u + more * charges[4], v + more * charges[5], penalty, sum(pnl), pnl)
    return leg, paid


def settle(x, s, case, n):
    token = (s.key, case, n)
    if token not in x.results:
        if case in ("partial", "impact", "supp_delay"):
            path = "delay" if case == "supp_delay" and s.role != "core" else "base"
            fee = "stress"
        else:
            path, fee = cost_and_path(case)
        paths = x.paths[s.key]
        if (s.role != "core" and path in ("plus5", "plus10", "quarter", "through")) or (
            path == "through" and path not in paths
        ):
            path = "base"
        x.results[token] = reprice(s, paths[path], fee, n, 2 if case == "impact" else 1)
    return x.results[token]


def operate(x, name, case, first=2021, *, journal=None, omit=None, exclude=None, mix=None, span=None, audit=True):
    require(case in CASES and (mix is None or case == "stress"), "EXECUTION_CASE")
    group, mode, p = ALL[name]
    slots = GROUPS[group]["slots"]
    agenda = x.agenda(name, case == "reverse", exclude)
    lo, hi = (FIRST[first], len(DAYS)) if span is None else span
    require(0 <= lo < hi <= len(DAYS) and (not audit or hi == len(DAYS)), "CALENDAR")
    days = DAYS[lo:hi]
    b = Account(days, [0] * len(days))
    flow = Counter()
    active = []
    for i in range(len(days)):
        if active:
            active = [t for t in active if t.end >= i]
        events = agenda.get(i + lo)
        if not events and not audit:
            b.cash += b.net[i]
            continue
        stage = "occupied" if active else ("rejected" if events else "idle")
        if events:
            flow["signals"] += len(events)
            for s, code, cap, q, target, risk, reserve in schedule(b.cash, mode, slots, events, active):
                got = 0
                if code == "attempt":
                    regime = mix[i + lo] if mix is not None else 0
                    if regime == 2 or s.key == omit:
                        code = "miss"
                    else:
                        n = 1 if case == "partial" else q
                        a = settle(x, s, "combined" if regime else case, n)
                        if isinstance(a, str):
                            code = a
                            if stage == "rejected" or (stage == "empty" and code == "band"):
                                stage = code
                        else:
                            got = n
                            leg, priced = a
                            end = i + len(priced.pnl) - 1
                            real_risk, capital = costs(s, n) if n != q else (risk, reserve)
                            t = Record(
                                s.k,
                                s.side,
                                (s.p,),
                                (s.month,),
                                i,
                                end,
                                b.cash,
                                cap,
                                real_risk,
                                capital,
                                leg,
                                priced,
                                None,
                            )
                            t.quantity, t.request, t.target, t.role, t.signal = n, q, target, s.role, s
                            active.append(t)
                            b.orders.append(t)
                            for j, v in enumerate(priced.pnl, i):
                                if j >= len(days):
                                    break
                                b.net[j] += v
                            stage = code = "trades"
                flow[code] += 1
                if journal is not None:
                    journal.append((s, b.cash, cap, target, q, got, risk, reserve, code))
        if audit:
            b.stages[stage] += 1
        b.cash += b.net[i]
    require(2 * flow["signals"] == sum(flow.values()) and flow["trades"] == len(b.orders), "PROPOSALS")
    b.signals, b.held_signals, b.flow = flow["signals"], flow["held"], flow
    if audit:
        b.execution = case
        b.shared = validate(b, slots, mode, case)
    return b


def audit_postings(t, case):
    ((a, b, c, d, u, v, shock),) = t.leg.costs
    n = t.quantity
    s = t.signal
    require(1 <= n <= t.request <= t.target <= 5 and (case != "partial" or n == 1), "WHOLE_CONTRACT")
    addon = (n - 1) * s.tick * 2
    require(t.risk == n * s.risk + addon and t.reserve == n * s.reserve + addon, "MULTIPLIER")
    high = case in (
        "combined",
        "stress",
        "plus5_stress",
        "plus10_stress",
        "through_stress",
        "impact",
        "partial",
        "supp_delay",
    )
    double = high or case == "double"
    count = (2 if double else 1) * n + (n - 1) * (2 if case == "impact" else 1)
    rate = n * (shock if high else 1)
    op = (c if double else a) * rate
    cl = (d if double else b) * rate
    daily = list(map(sum, t.leg.marks))
    daily[0] -= op + u * count
    daily[-1] -= cl + v * count
    discard = max(0, sum(daily)) if case == "thin" and t.leg.thin else 0
    daily[-1] -= discard
    require((op, cl, u * count, v * count, discard, sum(daily), daily) == t.priced, "REPRICE")
    return daily


def validate(b, slots, mode, case):
    """Audit joint funding at every new commitment. No retroactive financing or same-day reuse."""
    check = [0] * len(b.days)
    occupied = {}
    prefix = list(accumulate(b.net, initial=START))
    for t in b.orders:
        (p,) = t.products
        require(t.before == prefix[t.begin] and t.risk <= t.cap == source.budget(TIERS[p], t.before), "PRIOR_EQUITY")
        for i, value in enumerate(audit_postings(t, case), t.begin):
            check[i] += value
            occupied.setdefault(i, []).append(t)
    require(check == b.net and b.cash == prefix[-1] == START + sum(t.priced.net for t in b.orders), "CASH_SUM")
    peak_risk = peak_reserve = peak_margin = peak_slots = cohorts = cohort_over = worst_cohort = margin_days = 0
    for i, v in occupied.items():
        require(
            len(v) == len({t.products[0] for t in v}) <= slots,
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
            total = source.budget(CAP, prefix[i])
            if mode in CAPPED:
                require(sum(t.risk for t in v if t.role != "core") <= source.budget(1500, prefix[i]), "SLEEVE")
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


def measure(b):
    row = summary(b, True)
    row.update(
        lots=sum(t.quantity for t in b.orders),
        multi=sum(t.quantity > 1 for t in b.orders),
        exceeded_plan=sum(-t.priced.net > t.risk for t in b.orders),
        extra_slip=(2 if b.execution == "impact" else 1)
        * sum((t.quantity - 1) * (t.leg.costs[0][4] + t.leg.costs[0][5]) for t in b.orders),
        bounded_intraday=sum(t.role != "core" for t in b.orders),
    )
    for style in ("day", "swing", "core"):
        sub = [t for t in b.orders if t.role == style]
        row[style] = dict(trades=len(sub), lots=sum(t.quantity for t in sub), net=sum(t.priced.net for t in sub))
    require(
        row["lots"] >= row["trades"] and sum(row[k]["net"] for k in ("day", "swing", "core")) == row["net"], "PARTS"
    )
    return row
