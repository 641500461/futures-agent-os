"""Separate breadth from allocation. Pooled runs can hold only one contract across all products."""

from __future__ import annotations

import argparse
from collections import Counter
from types import SimpleNamespace

from rotation_rules import (
    HERE,
    COMMON,
    PRODUCTS,
    PRIMARY,
    HOLDOUT,
    EQUAL,
    META,
    require,
    read,
    publish,
    src,
    source,
)
from rotation_walk import panel
from rotation_eval import RESULT, classify, replay
from rotation_source import history
from spread_account import identity, scenario, reprice
from spread_eval import validate_book
from spread_signals import CASES
from cashbook import Account, Record
from focus_eval import BOTH, concentration, resample, curve
from spread_statistics import synchronized

GROUP = {"focus": tuple(PRIMARY), "other": HOLDOUT, "all": PRODUCTS}
ORDERS = ("small", "large")
POOLS = len(COMMON) * len(GROUP) * len(ORDERS)
FAMILY = META["accounts"] + POOLS
OUT = HERE / "breadth.json.gz"


def select(inputs, capital, order, limits=None):
    """Earliest available cutoff wins. At a tie use only planned risk then the product code."""
    require(order in ORDERS, "POOL_ORDER")
    direction = 1 if order == "small" else -1
    candidates = sorted(
        (cut, direction * risk, p)
        for p, cut, risk, margin in inputs
        if risk <= source.budget(EQUAL if limits is None else limits[p], capital) and margin <= capital
    )
    if not candidates:
        return None, 0
    first = candidates[0][0]
    return candidates[0][2], sum(t == first for t, r, p in candidates)


def compete(x, markets, key, order, case, *, limits=None):
    """One pass. Flat equity changes by daily postings. A denied or missed fill cannot be replaced."""
    days = x[markets[0]].days
    require(all(x[p].days == days for p in markets) and len(set(markets)) == len(markets), "ORDER_DATES")
    account = Account(days, [0] * len(days))
    booked = -1
    chosen = Counter()
    activity = Counter()
    distribution = Counter()
    net = Counter()
    for i, d in enumerate(days):
        if i <= booked:
            account.stages["occupied"] += 1
            account.cash += account.net[i]
            continue
        entries = {}
        for p in markets:
            obs = x[p].tables[key][i]
            if obs:
                entries[p] = obs
        plans = [(p, v["cut"], v["risk"], v["reserve"]) for p, v in entries.items()]
        pick, n = select(plans, account.cash, order, limits)
        if not pick:
            account.stages["unfunded" if plans else "idle"] += 1
            continue
        chosen[pick] += 1
        activity["collisions"] += int(n > 1)
        activity["competing_signals"] += n - 1
        event = entries[pick]
        v = event["paths"][scenario(case)]
        if isinstance(v, str):
            require(v in ("band", "empty"), "BAD_SHARED_PATH")
            account.stages[v] += 1
            continue
        leg = SimpleNamespace(**v)
        priced = reprice(leg, case)
        booked = i + len(priced.pnl) - 1
        require(
            days[booked] == leg.through and d[:4] == leg.through[:4] and event["products"] == [pick], "POOL_MATURITY"
        )
        side = event["side"] * (-1 if case == "reverse" else 1)
        rec = Record(
            key,
            side,
            (pick,),
            tuple(event["months"]),
            i,
            booked,
            account.cash,
            source.budget(EQUAL if limits is None else limits[pick], account.cash),
            event["risk"],
            event["reserve"],
            leg,
            priced,
            None,
        )
        account.orders.append(rec)
        account.net[i : booked + 1] = priced.pnl
        account.cash += account.net[i]
        account.stages["trades"] += 1
        net[pick] += priced.net
        distribution[pick] += 1
    validate_book(account, case)
    require(
        sum(net.values()) == account.metric["net"] and sum(distribution.values()) == len(account.orders), "POOL_LEDGER"
    )
    return account, dict(selected=chosen, net=net, executed=distribution, **activity)


def independent(books, markets):
    """A synchronized sum of independent one-lot P&L paths. Never a shared account."""
    m = {p: books[p].metric for p in markets}
    annual = Counter()
    totals = {}
    for p, row in m.items():
        annual.update(row["annual"])
        totals[p] = row["net"]
    path = [sum(x) for x in zip(*(books[p].net for p in markets), strict=True)]
    total = sum(path)
    require(total == sum(totals.values()) == sum(annual.values()), "INDEPENDENT")
    leave = {p: total - v for p, v in totals.items()}
    return dict(
        n=len(markets),
        net=total,
        count=sum(row["trades"] for row in m.values()),
        names=totals,
        annual=annual,
        positive=sum(x > 0 for x in totals.values()),
        active=sum(bool(row["trades"]) for row in m.values()),
        ex_product=min(leave.values()),
        omitting=leave,
        ex_year=total - max(0, max(annual.values())),
    ), path


def replacement(a, b):
    """Preserved entry identities versus added or displaced positions after enlarging the universe."""

    def receipts(book):
        return {(v.begin, v.products[0]): v.priced.net for v in book.orders}

    left, right = receipts(a), receipts(b)
    common = left.keys() & right.keys()
    lost = left.keys() - common
    new = right.keys() - common
    require(all(left[k] == right[k] for k in common), "POOL_COMMON")
    extra = sum(right[k] for k in new if k[1] in HOLDOUT)
    released = sum(right[k] for k in new if k[1] not in HOLDOUT)
    displaced = sum(left[k] for k in lost)
    delta = extra + released - displaced
    require(delta == b.cash - a.cash, "POOL_CHANGE")
    return dict(
        kept=len(common),
        lost=len(lost),
        added=len(new),
        outside=sum(k[1] in HOLDOUT for k in new),
        extra=extra,
        subsequent_focus=released,
        displaced=displaced,
        delta=delta,
    )


def record(book):
    return [
        [
            r.begin,
            r.end,
            r.products[0],
            r.months[0],
            r.side,
            r.before,
            r.cap,
            r.risk,
            r.leg.start,
            r.leg.end,
            r.leg.reason,
            r.priced.net,
            r.priced.fee_in + r.priced.fee_out,
            r.priced.slip_in + r.priced.slip_out,
        ]
        for r in book.orders
    ]


def corrected(paths, denominator, pace):
    subset = {k: v for k, v in paths.items() if sum(v) > 0}
    samples = [
        synchronized(subset, width, META["draws"], denominator, META["wider"], pace=pace) for width in META["widths"]
    ]
    return {k: [s[k] for s in samples] if k in subset else [] for k in paths}


def summarize(x, results, pace):
    kept = {}
    all_paths = {}
    aggregate = {}
    raw = {}
    before = {}
    increments = {}
    for key in COMMON:
        raw[key] = {}
        aggregate[key] = {}
        increments[key] = {}
        tag = identity(key, EQUAL)
        for c in BOTH:
            books = {p: replay(x[p], p, tag, c) for p in PRODUCTS}
            for p, b in books.items():
                require(b.metric["net"] == results[p][tag]["metrics"][c]["net"], "UNIVERSE")
            for g, markets in GROUP.items():
                stats, v = independent(books, markets)
                aggregate[key].setdefault(g, {})[c] = stats
                all_paths[key, g, c] = v
        for priority in ORDERS:
            raw[key][priority] = {}
            increments[key][priority] = {}
            for g, markets in GROUP.items():
                trials = {}
                compact = {}
                for c in CASES:
                    book, usage = compete(x, markets, key, priority, c)
                    m = dict(book.metric)
                    if c in BOTH:
                        m.update(concentration(book))
                        compact[c] = dict(**usage, positions=record(book))
                        if g == "focus":
                            before[c] = book
                        elif g == "all":
                            increments[key][priority][c] = replacement(before[c], book)
                    if c == "base":
                        kept[key, priority, g] = curve(book)
                    trials[c] = m
                raw[key][priority][g] = dict(metrics=trials, detail=compact)
                pace.pace()
    require(len(kept) == POOLS == 36 and len(all_paths) == 36, "POOL_FAMILY")
    pblocks = corrected(kept, FAMILY, pace)
    iblocks = resample(all_paths, len(all_paths), pace=pace)
    for (k, r, g), block in pblocks.items():
        a = raw[k][r][g]
        a.update(blocks=block, screen=classify(a, block))
    for (k, g, c), block in iblocks.items():
        aggregate[k][g][c].update(blocks=block)
    return dict(pooled=raw, separate=aggregate, changes=increments)


def run(check=False):
    rows = history()
    x = {p: panel(rows, p) for p in PRODUCTS}
    report = summarize(x, read(RESULT)["products"], src.Pacer())
    publish(OUT, report, check)
    print(
        "shared",
        POOLS,
        "passed",
        sum(g["screen"]["full"] for a in report["pooled"].values() for b in a.values() for g in b.values()),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
