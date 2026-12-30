"""Audit common intents, same-delivery entries, duplicate outcomes and original account composition."""

from __future__ import annotations
from collections import defaultdict
from itertools import combinations, product
import argparse
from hp_rules import (
    HERE,
    PREV,
    PRODUCTS,
    COPPER,
    COTTON,
    LONGS,
    RAW,
    ANCHOR,
    CF,
    CU,
    PP,
    BENCH,
    BOTH,
    DAYS,
    FIRST,
    YEARS,
    require,
    read,
    publish,
    src,
    OVERLAY,
    MIRROR,
)
from hp_book import build, schedule, run
from hp_eval import PERIOD, CASH
from next_overlap import stamp
from protect_labels import content

SAME = HERE / "shared.csv"
POOLS = HERE / "unique.csv"
STRESS = HERE / "friction.csv"
HOLD = HERE / "unchanged.csv"
PRIOR = HERE / "old-postings.csv"


def key(o):
    return (
        o.signal.i,
        o.signal.month,
        o.signal.side,
        o.quantity,
        o.leg.start,
        o.leg.end,
        o.priced.net,
        tuple(o.priced.pnl),
    )


def overlap(t, books, left, right, y, c):
    old, new = ({o.signal.i: o for o in books[k].orders} for k in (left, right))
    common = old.keys() & new.keys()
    require(
        all(old[d].signal.month == new[d].signal.month and old[d].leg.start == new[d].leg.start for d in common),
        "SAME_DAY",
    )

    def source(k):
        root = RAW.get(k)
        return {i for i in t.intents[root] if i >= FIRST[y]} if root else {s.i for s in t.groups[k] if s.i >= FIRST[y]}

    u, v = map(source, (left, right))

    def sent(k):
        return {s.i for s in t.groups[k] if s.i >= FIRST[y]}

    def net(k, days):
        return sum(k[d].priced.net for d in days)

    return dict(
        restart=y,
        cost=c,
        left=left,
        right=right,
        raw_left=len(u),
        raw_right=len(v),
        raw_together=len(u & v),
        offered_together=len(sent(left) & sent(right)),
        entry_left=len(old),
        entry_right=len(new),
        together=len(common),
        same_direction=sum(old[d].side == new[d].side for d in common),
        same_pnl=sum(key(old[d]) == key(new[d]) for d in common),
        left_shared=net(old, common),
        right_shared=net(new, common),
        left_only=net(old, old.keys() - common),
        right_only=net(new, new.keys() - common),
        occupied=sum(
            any(max(o.leg.start, b.leg.start) < min(o.leg.end, b.leg.end) for b in old.values()) for o in new.values()
        ),
    )


def friction(k, y, c, b):
    rows = []
    for period in ("all", *(str(d) for d in YEARS if d >= y)):
        items = [o for o in b.orders if period == "all" or DAYS[o.signal.i].startswith(period)]
        total = sum(o.priced.net for o in items)
        fee = sum(o.priced.fee_in + o.priced.fee_out for o in items)
        slip = sum(o.priced.slip_in + o.priced.slip_out for o in items)
        ticks = sum(o.quantity * (o.signal.tick + o.leg.costs[0][5]) for o in items)
        gain = sum(sum(map(sum, o.leg.marks)) for o in items)
        require(total == gain - fee - slip, "FRICTION")
        rows.append(
            dict(
                account=k,
                restart=y,
                cost=c,
                period=period,
                trades=len(items),
                lots=sum(o.quantity for o in items),
                gross=gain,
                fee=fee,
                slip=slip,
                net=total,
                one_more_per_side=total - ticks,
                two_more_per_side=total - 2 * ticks,
                adverse_per_round=ticks,
                peak_reserve=max((o.reserve for o in items), default=0),
                worst_loss=min([0, *[o.priced.net for o in items]]),
                no_best=total - max([0, *[o.priced.net for o in items]]),
            )
        )
    require(sum(v["net"] for v in rows[1:]) == rows[0]["net"] == sum(b.net), "SPANS")
    return rows


def evaluate(check=False):
    t = build()
    a = schedule(t)
    sets = {CU: ("C05", "audit-F", *COPPER), CF: COTTON, PP: LONGS}
    comparisons = [
        *combinations(("CS5", "CS6", "CB3", "CW1", "CBU", "CWU"), 2),
        *combinations(("PL3", "PL5", "P35"), 2),
    ]
    for p in (CF, PP):
        comparisons.extend((ANCHOR[p], k) for k in sets[p])
    accounts = read(CASH)["accounts"]
    prior = read(PREV / "accounts.json.gz")["accounts"]
    direct, groups, shared, costs, original = [], [], [], [], []
    pace = src.Pacer()
    for y, c in product(PERIOD, BOTH):
        books = {k: run(a, k, c, y) for k in BENCH}
        control = books["original"]
        for p in PRODUCTS:
            postings = [o for o in control.orders if o.signal.p == p]
            original.append(
                dict(
                    restart=y,
                    cost=c,
                    product=p,
                    trades=len(postings),
                    lots=sum(o.quantity for o in postings),
                    net=sum(o.priced.net for o in postings),
                    peak_risk=max((o.risk for o in postings), default=0),
                    reserve=max((o.reserve for o in postings), default=0),
                    peak_margin=max((o.leg.margin for o in postings), default=0),
                )
            )
            for o in postings:
                direct.append(
                    dict(
                        restart=y,
                        cost=c,
                        product=p,
                        signal=o.signal.k,
                        month=o.signal.month,
                        trade_day=DAYS[o.signal.i],
                        side=o.side,
                        lots=o.quantity,
                        entry=stamp(o.leg.start),
                        exit=stamp(o.leg.end),
                        through=o.leg.through,
                        reason=o.leg.reason,
                        risk=o.risk,
                        reserve=o.reserve,
                        cap=o.cap,
                        net=o.priced.net,
                    )
                )
        require(sum(r["net"] for r in original[-len(PRODUCTS) :]) == sum(control.net), "HOLD")
        for p, arms in sets.items():
            memo = defaultdict(list)
            for k in arms:
                memo[tuple(map(key, books[k].orders))].append(k)
            for z, labels in memo.items():
                groups.append(
                    dict(
                        product=p,
                        restart=y,
                        cost=c,
                        trades=len(z),
                        net=sum(v[-2] for v in z),
                        count=len(labels),
                        rules="|".join(labels),
                    )
                )
        shared.extend(overlap(t, books, left, right, y, c) for left, right in comparisons)
        for k, b in books.items():
            rows = friction(k, y, c, b)
            expected = accounts[k][PERIOD[y]][c]
            require(rows[0]["one_more_per_side"] == expected["extra_tick_fixed"], "COST_STRESS")
            costs.extend(rows)
            if k in [OVERLAY[v] for v in MIRROR]:
                require(
                    k in prior
                    and all(
                        expected[f] == prior[k][PERIOD[y]][c][f]
                        for f in ("net", "dd", "trades", "gross", "fee", "slip", "counts", "annual", "ex3")
                    ),
                    "MIRRORED_OVERLAY",
                )
        pace.pace()
    for path, rows in ((SAME, shared), (POOLS, groups), (STRESS, costs), (HOLD, original), (PRIOR, direct)):
        publish(path, content(rows), check)
    print("Cross checks", len(shared), len(groups), len(costs), len(original), len(direct))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
