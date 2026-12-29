"""Book a batch from prior observable information before resolving any of its fills."""

from __future__ import annotations
from collections import Counter
from quality_rules import (
    DAYS,
    FIRST,
    START,
    TIERS,
    CASES,
    REGISTRY as SPECS,
    POLICIES as GROUPS,
    MODES,
    PP,
    CF,
    Y,
    scope,
    require,
)
from size_book import Account, Record, costs, settle, validate, measure  # noqa:F401


def second(rule, s, used):
    if not used or rule == "all":
        return True
    if rule in ("no", "solo"):
        return False
    first = next(iter(used.values()))
    if rule == "incoming":
        return s.p == PP
    if rule == "release":
        return first.p == PP
    if rule == "shared":
        return PP in (first.p, s.p)
    opposite = s.side != first.side
    if rule == "prior":
        return first.i < s.i and opposite
    if rule == "opposite":
        return opposite
    if rule == "ppOnly":
        return s.p == PP
    if rule in ("counter", "lightOnly"):
        return s.p in (PP, CF, Y) and (rule == "lightOnly" or opposite)
    require(rule == "spare", "SECOND")
    return True


def target(s, z, mode, capital, drawdown, realized, committed):
    ppm, limit, gate = MODES[mode]
    if gate == "never":
        return 1
    if gate == "friction" and (z.friction * 10 > s.risk or z.gap > z.distance):
        return 1
    if gate == "trend" and not z.week == z.move20 == z.direction:
        return 1
    if gate == "drawdown" and drawdown * 200 >= capital:
        return 1
    aim = capital * min(TIERS[s.p], ppm) // 1_000_000
    n = min(
        limit,
        (aim + 4 * s.tick) // (s.risk + 4 * s.tick),
        (capital // 10 + 2 * s.tick) // (s.reserve + 2 * s.tick),
    )
    if gate in ("earned", "local"):
        money = sum(realized.values()) - committed if gate == "earned" else realized[s.p]
        n = min(n, 1 + max(0, money) // (s.risk + 2 * s.tick))
    return max(1, n)


def schedule(cash, peak, realized, group, mode, events, active, terms):
    """The active list contains only (original signal, committed risk, reserved funds)."""
    settings = GROUPS[group]
    slots = settings["slots"]
    rule = settings["secondary"]
    capital = max(0, min(cash, START))
    room = capital // 200 - sum(r for s, r, h in active)
    free = cash - sum(h for s, r, h in active)
    committed = sum(r - s.risk for s, r, h in active)
    used = {s.p: s for s, r, h in active}
    plan = []
    for s in events:
        own = TIERS[s.p] * capital // 1_000_000
        limited = bool(used) and slots == 2 and rule not in ("all", "shared", "release", "incoming")
        sleeve = capital * 1500 // 1_000_000 if limited else capital // 200
        want = target(s, terms[s.key], mode, capital, peak - cash, realized, committed) if s.p in settings["add"] else 1
        qty = risk = reserve = 0
        if s.p in used or len(active) >= slots:
            code = "held"
        elif s.risk > own:
            code = "budget"
        elif s.reserve > cash:
            code = "capital"
        elif len(used) >= slots:
            code = "competing"
        elif s.risk > room:
            code = "joint"
        elif s.reserve > free:
            code = "capital"
        elif not second(rule, s, used):
            code = "condition"
        elif s.risk > sleeve:
            code = "sleeve"
        else:
            affordable = min(room, own, sleeve)
            qty = min(
                want,
                (affordable + 2 * s.tick) // (s.risk + 2 * s.tick),
                (free + 2 * s.tick) // (s.reserve + 2 * s.tick),
            )
            risk, reserve = costs(s, qty)
            require(1 <= qty <= 5 and risk <= affordable and reserve <= free, "LIMIT")
            room -= risk
            free -= reserve
            committed += risk - s.risk
            used[s.p] = s
            code = "attempt"
        plan.append((s, code, own, qty, want, risk, reserve))
    return plan


def operate(x, name, case, first=2021, *, journal=None, omit=None, exclude=None, mix=None, span=None, audit=True):
    require(case in CASES and (mix is None or case == "stress"), "EXECUTION_CASE")
    group, mode, p = SPECS[name]
    slots = GROUPS[group]["slots"]
    if group == "solo":
        require(exclude in (None, PP), "SOLO")
        exclude = PP
    agenda = x.agenda(scope(name), case == "reverse", exclude)
    lo, hi = (FIRST[first], len(DAYS)) if span is None else span
    require(0 <= lo < hi <= len(DAYS) and (not audit or hi == len(DAYS)), "CALENDAR")
    days = DAYS[lo:hi]
    b = Account(days, [0] * len(days))
    flow = Counter()
    active = []
    realized = Counter()
    peak = START
    for i in range(len(days)):
        if active:
            for t in active:
                if t.end < i:
                    realized[t.signal.p] += t.priced.net
            active = [t for t in active if t.end >= i]
        peak = max(peak, b.cash)
        events = agenda.get(i + lo)
        if not events and not audit:
            b.cash += b.net[i]
            continue
        stage = "occupied" if active else ("rejected" if events else "idle")
        if events:
            flow["signals"] += len(events)
            for s, code, cap, q, target, risk, reserve in schedule(
                b.cash, peak, realized, group, mode, events, [(t.signal, t.risk, t.reserve) for t in active], x.terms
            ):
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
        b.shared = validate(b, slots, "one", case)
    return b
