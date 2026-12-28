"""One funded lot at a time. A market may win a slot using only its proposal and current flat cash."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from types import SimpleNamespace

from five_rules import (
    ANCHOR,
    PRIMARY,
    PRODUCTS,
    PRIORITY,
    TIERS,
    YEARS,
    DAYS,
    CASES,
    require,
    source,
    prior,
    fixed,
)
from five_source import unpack, history, part, read, STAGE, SAVED, BATCHES
from spread_account import scenario, reprice, metrics, identity
from spread_eval import validate_book
from cashbook import Account, Record
from focus_eval import concentration

POOL = {"first2": PRIORITY, "five": PRODUCTS}
PICKS = ("anchor", "focus", "rolling")
TRAIN_CASES = ("base", "stress", "delay", "combined")


@dataclass(frozen=True)
class Panel:
    days: tuple
    signals: dict


def check_sessions(coverage, lo, hi):
    # The provider adapter matches every main-contract quarter stamp to the
    # exchange grid. Positive volume in every quarter guarantees at least one
    # executable five-minute open there, including 14:30 and 14:45.
    for p in PRODUCTS:
        c = coverage[p]
        expected = sum(bool(prior.lots(p, d)[0]) for d in DAYS[lo:hi])
        require(
            c["main_days"] == expected
            and c["main_bars"] * 3 == c["main_5m"]
            and c["main_bars"] >= 15 * expected
            and c.get("main_empty", 0) == 0,
            "MISSING_ACTIVE_QUARTER",
        )


def verified_history(year=2027, staged=False):
    rows = history(year, staged)
    for n, (lo, hi, end, _) in enumerate(BATCHES):
        if lo >= len(rows):
            break
        require(end <= len(rows), "OPEN_PREFIX")
        check_sessions(read(part(STAGE if staged else SAVED, n))["coverage"], lo, hi)
    return rows


def panel(rows):
    dates = tuple(r["day"] for r in rows)
    require(dates == DAYS[: len(rows)] and dates, "TIMELINE")
    return Panel(dates, {p: tuple(unpack(p, r["markets"][p]) for r in rows) for p in PRODUCTS})


def accounts():
    for p in PRODUCTS:
        for k, tier in fixed(p):
            yield p, identity(k, tier)
        yield p, "rolling"
    for group in POOL:
        for name in PICKS:
            yield group, name


def policy(p, name, decisions=None):
    if p in POOL:
        require(name in PICKS, "GROUP_PLAN")
        group = POOL[p]
        rules = PRIMARY if name == "focus" else ANCHOR
    else:
        require(p in PRODUCTS, "MARKET")
        group = (p,)
        if name != "rolling":
            k, t = name.split("-")
            require((k, int(t)) in fixed(p), "BUDGET")
            return {p: (k, int(t))}
    if name == "rolling":
        require(decisions is not None and set(decisions) == set(YEARS[2:]), "ROLLING_DECISIONS")
        return {
            y: {
                m: (decisions[y]["choices"][m]["key"], TIERS[m])
                for m in group
                if decisions[y]["choices"][m]["key"] is not None
            }
            for y in YEARS[2:]
        }
    return {m: (rules[m], TIERS[m]) for m in group}


def choice(options):
    """Tie-break on planned loss before inspecting availability of the entry bar."""
    return min(options, key=lambda p: (options[p][1]["cut"], options[p][1]["risk"], p), default=None)


def operate(x, rule, case, *, first=None, journal=None, timing=None, exclude=frozenset()):
    require(case in CASES and timing in (None, "plus5", "plus10"), "COST_CASE")
    adaptive = set(rule) == set(YEARS[2:])
    first = first or (2023 if adaptive else 2021)
    require(first in YEARS and (not adaptive or first >= 2023), "CASH_START")
    offset = next(i for i, d in enumerate(x.days) if int(d[:4]) >= first)
    dates = x.days[offset:]
    b = Account(dates, [0] * len(dates))
    flow = Counter()
    busy = -1
    for i, d in enumerate(dates):
        day = rule[int(d[:4])] if adaptive else rule
        proposals = {}
        caps = {}
        for p, (k, tier) in day.items():
            menu = x.signals[p][i + offset]
            if not menu or k not in menu:
                continue
            e = menu[k]
            flow["signals"] += 1
            cap = source.budget(tier, b.cash)
            caps[p] = cap
            if i <= busy:
                reject = "held"
            elif (d, p) in exclude:
                reject = "excluded"
            elif e["risk"] > cap:
                reject = "budget"
            elif e["reserve"] > b.cash:
                reject = "capital"
            else:
                proposals[p] = (k, e)
                continue
            flow[reject] += 1
            if journal is not None:
                journal.append((d, p, k, reject, 0 if i <= busy else cap, e))
        pick = choice(proposals)
        if i <= busy:
            b.stages["occupied"] += 1
            b.cash += b.net[i]
            continue
        if pick is None:
            b.stages["rejected" if caps else "idle" if day else "cash"] += 1
            continue
        for p, (k, e) in proposals.items():
            if p != pick:
                flow["competing"] += 1
                if journal is not None:
                    journal.append((d, p, k, "competing", caps[p], e))
        k, event = proposals[pick]
        path_name = timing or scenario(case)
        raw = event["paths"][path_name]
        if isinstance(raw, str):
            require(raw in ("empty", "band"), "UNPRICED")
            status = raw
        else:
            leg = SimpleNamespace(**raw)
            px = reprice(leg, case)
            busy = i + len(px.pnl) - 1
            require(i <= busy < len(dates) and dates[busy] == leg.through and leg.through[:4] == d[:4], "CLOSE_DATE")
            require(
                event["products"] == [pick]
                and len(event["months"]) == 1
                and (not b.orders or b.orders[-1].leg.end < leg.start),
                "ORDER_PATH",
            )
            record = Record(
                k,
                event["side"] * (-1 if case == "reverse" else 1),
                (pick,),
                tuple(event["months"]),
                i,
                busy,
                b.cash,
                caps[pick],
                event["risk"],
                event["reserve"],
                leg,
                px,
                None,
            )
            b.orders.append(record)
            b.net[i : busy + 1] = px.pnl
            b.cash += px.pnl[0]
            status = "trades"
        b.stages[status] += 1
        flow[status] += 1
        if journal is not None:
            journal.append((d, pick, k, status, caps[pick], event))
    require(b.cash == prior.START + sum(b.net) and sum(flow.values()) == 2 * flow["signals"], "ALL_SIGNALS")
    b.signals, b.held_signals, b.flow = flow["signals"], flow["held"], flow
    validate_book(b, case)
    return b


def measure(b, full=False):
    m = metrics(b)
    m.update(flow=dict(b.flow))
    if full:
        m.update(concentration(b))
    return m
