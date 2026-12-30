"""Compare every fixed and annual rule over precisely the same closed sessions from 2023."""

from __future__ import annotations

import argparse
from collections import Counter

from five_rules import HERE, PRODUCTS, ANCHOR, DAYS, YEARS, TIERS, src, read, publish, require
from five_book import POOL, policy, panel, operate, verified_history, accounts, measure, identity
from five_train import frozen
from five_eval import RESULT, BOTH, designated, DESIGN
from five_labels import MARKETS, CASES, amount, content
from five_tables import bounds, blocks
from spread_statistics import synchronized

PLAN = read(HERE / "common-period.json")
START = next(i for i, d in enumerate(DAYS) if d.startswith("2023"))
DATES = DAYS[START:]
WIDTHS = (10, 20, 40)
COUNT = 170
OUTPUT = HERE / "common-results.json.gz"
require(
    [DATES[0], DATES[-1]] == PLAN["dates"] and tuple(DESIGN["widths"]) == WIDTHS and DESIGN["draws"] == 200000,
    "SAME_DATES",
)


def ledger(b):
    # Check by contract life and annual flow, independently of stored book cash and statistics.
    require(tuple(b.days) == DATES, "NO_PADDING")
    net = [0] * len(DATES)
    annual = Counter({str(y): 0 for y in YEARS[2:]})
    for t in b.orders:
        pnl = t.priced
        marks = list(map(sum, t.leg.marks))
        marks[0] -= pnl.fee_in + pnl.slip_in
        marks[-1] -= pnl.fee_out + pnl.slip_out
        require(DATES[t.begin][:4] == DATES[t.end][:4] and sum(marks) == pnl.net, "COST")
        annual[DATES[t.begin][:4]] += pnl.net
        for i, v in enumerate(marks, t.begin):
            net[i] += v
    require(net == b.net and dict(annual) == b.metric["annual"], "DAILY")
    return net


def difference(left, right):
    """Accounts can choose different markets on the same date. Pair their actual cash, not contracts."""
    require(tuple(left.days) == tuple(right.days) == DATES, "COMMON_ALIGNMENT")
    delta = [new - old for old, new in zip(left.net, right.net, strict=True)]
    annual = Counter()
    for d, v in zip(DATES, delta, strict=True):
        annual[d[:4]] += v
    entries = Counter()
    for book, sign in ((left, -1), (right, 1)):
        for t in book.orders:
            entries[t.begin] += sign * t.priced.net
    total = sum(delta)
    require(total == sum(entries.values()) == right.cash - left.cash, "COMMON_NET")
    return dict(
        delta=total,
        annual=dict(annual),
        ex3=total - sum(sorted((v for v in entries.values() if v > 0), reverse=True)[:3]),
        after_year=total - max(0, max(annual.values())),
    ), delta


def build(x, decisions, ref, pace):
    series = {}
    store = {}
    books = {}
    for p, n in accounts():
        rule = policy(p, n, decisions)
        for c in BOTH:
            b = operate(x, rule, c, first=2023)
            books[p, n, c] = b
            m = measure(b, True)
            require(m == ref[p][n]["recent"][c], "RESTART")
            series[p, n, c] = ledger(b)
            store[p, n, c] = dict(
                kind="account",
                net=m["net"],
                annual=m["annual"],
                ex3=m["ex3"],
                after_year=m["after_year"],
                after_both=m["after_both"],
            )
        pace.pace()
    for p in (*PRODUCTS, *POOL):
        a = identity(ANCHOR[p], TIERS[p]) if p in PRODUCTS else "anchor"
        for left in [a, designated(p)]:
            for c in BOTH:
                z, path = difference(books[p, left, c], books[p, "rolling", c])
                name = "rolling-" + left
                series[p, name, c] = path
                store[p, name, c] = dict(
                    kind="paired",
                    net=z["delta"],
                    annual=z["annual"],
                    ex3=z["ex3"],
                    after_year=z["after_year"],
                    after_both=None,
                )
    require(len(series) == len(store) == COUNT, "COMMON_FAMILY")
    return series, store


def simulate(series, pace):
    # Exact duplicate ledgers share arithmetic only, never the correction denominator.
    ix = {}
    refs = {}
    for k, path in series.items():
        require(len(path) == len(DATES), "DATES")
        if sum(path) > 0:
            refs[k] = ix.setdefault(tuple(path), len(ix))
    unique = {v: list(k) for k, v in ix.items()}
    out = [synchronized(unique, w, DESIGN["draws"], COUNT, DESIGN["wider"], pace=pace) for w in WIDTHS]
    return {k: [a[refs[k]] for a in out] if k in refs else [] for k in series}


def run(check=False):
    pace = src.Pacer()
    series, items = build(panel(verified_history()), frozen(), read(RESULT)["accounts"], pace)
    tests = simulate(series, pace)
    rows = []
    detail = {"blocks": []}
    outcomes = {}
    for (p, n, c), r in items.items():
        path = series[p, n, c]
        test = tests[p, n, c]
        require(sum(path) == r["net"] == sum(r["annual"].values()), "TOTAL")
        blocks(detail, MARKETS[p], n, c, COUNT, test)
        yearly = r["annual"]
        first = yearly["2023"] + yearly["2024"]
        rows.append(
            {
                "研究组": MARKETS[p],
                "规则或重选减对照": n,
                "成本": CASES[c],
                "性质": "账户" if r["kind"] == "account" else "配对变化",
                "净额元": amount(r["net"]),
                "2023至24元": amount(first),
                "2025至末日元": amount(r["net"] - first),
                **{str(y) + "元": amount(yearly[str(y)]) for y in YEARS[2:]},
                "去三笔或三项元": amount(r["ex3"]),
                "去最好年元": amount(r["after_year"]),
                "去最好年再去三笔元": amount(r["after_both"]),
                **bounds(test),
            }
        )
        outcomes.setdefault(p, {}).setdefault(n, {})[c] = {**r, "bounds": test}
    publish(OUTPUT, dict(first=DATES[0], last=DATES[-1], length=len(DATES), family=COUNT, items=outcomes), check)
    publish(HERE / "common.csv", content(rows), check)
    publish(HERE / "common-blocks.csv", content(detail["blocks"]), check)
    print(
        "Common period",
        len(DATES),
        "sessions",
        len(rows),
        "accounts and contrasts",
        len(detail["blocks"]),
        "block tests",
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
