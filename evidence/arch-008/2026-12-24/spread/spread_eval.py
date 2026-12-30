"""Evaluate the full frozen grid and ten prior-years-only policies. Run offline."""

from __future__ import annotations

import argparse
from collections import Counter
from spread_source import HERE, DAYS, TIERS, PRODUCTS, START, INDEX, require, publish, read, src
from spread_signals import CASES, KEYS, STATS
from spread_collect import assemble
from spread_audit import audit
from spread_account import WALK, operate, calendar, metrics, matched, ledger, walk_plan, identity
from spread_statistics import blocks, grade
from spread_training import compare

OUTPUT = HERE / "evaluation.json.gz"


def validate_book(book, case):
    """Rebuild actual daily balances without using cashbook.price or an account summary."""
    running = START
    result = [0] * len(book.days)
    after = -1
    for t in book.orders:
        require(t.before == running and t.risk <= t.cap and t.reserve <= running and t.begin > after, "TRADE_ENVELOPE")
        raw = t.leg
        weight = 2 if case in ("stress", "combined", "double") else 1
        stress = case in ("stress", "combined")
        op = cl = 0
        marks = list(map(sum, raw.marks))
        for pos, (a, b, c, d, u, v, shock) in enumerate(raw.costs):
            if pos == 1 and case == "legging":
                x, y, a, b = raw.impact
                u += x
                v += y
            op += (a if weight == 1 else c) * (shock if stress else 1) + u * weight
            cl += (b if weight == 1 else d) * (shock if stress else 1) + v * weight
        require(op == t.priced.fee_in + t.priced.slip_in and cl == t.priced.fee_out + t.priced.slip_out, "FILL_COST")
        marks[0] -= op
        marks[-1] -= cl
        if case == "thin" and raw.thin:
            marks[-1] -= max(0, sum(marks))
        require(marks == t.priced.pnl and sum(marks) == t.priced.net, "CASH_RECEIPT")
        running += sum(marks)
        result[t.begin : t.end + 1] = marks
        after = t.end
    require(result == book.net and running == book.cash == START + book.metric["net"], "FINAL_BALANCE")
    require(sum(book.metric["annual"].values()) == sum(result) == sum(book.metric["halves"].values()), "CALENDAR_SUM")
    require(sum(book.metric["counts"].values()) == len(book.orders), "TRADE_COUNT")


def summarize(panel, pace, tally, paths, tag, key=None, tier=None, policy=None, first=None, last=None):
    books = {}
    outcomes = {}
    for case in CASES:
        b = operate(panel, case, key, tier, policy=policy)
        validate_book(b, case)
        m = metrics(b)
        outcomes[case] = m
        tally["replays"] += 1
        tally["orders"] += m["trades"]
        tally["legs"] += m["legs"]
        tally["open"] += int(m["incomplete"])
        if case in ("base", "stress"):
            books[case] = b
    a = books["base"]
    start = INDEX[a.days[0]]
    paths[tag] = [0] * start + a.net
    daily = [[i + start, v] for i, v in enumerate(a.net) if v]
    require(sum(x[1] for x in daily) == a.cash - START, "SPARSE_CURVE")
    row = dict(key=key or WALK, tier=tier, metrics=outcomes, ledger=ledger(a), daily=daily, offset=start)
    if key:
        row["match"] = {k: matched((first or books)[k], books[k]) for k in books}
        row["step"] = {k: matched((last or books)[k], books[k]) for k in books}
    if pace:
        pace.pace()
    return row, books


def product(panel, p, pace, tally, paths):
    scores = {}
    policy, choices = walk_plan(panel, pace)
    for key in KEYS:
        first = last = None
        for tier in TIERS:
            name = identity(key, tier)
            scores[name], current = summarize(panel, pace, tally, paths, (p, name), key, tier, first=first, last=last)
            first = first or current
            last = current
    scores[WALK], _ = summarize(panel, pace, tally, paths, (p, WALK), policy=policy)
    return dict(scores=scores, choices=choices)


def evaluate(archive, pace):
    products = {}
    paths = {}
    tally = Counter()
    for p in PRODUCTS:
        products[p] = product(calendar(archive, p), p, pace, tally, paths)
        src.log("evaluated", p, tally["replays"])
    require(len(paths) == STATS["family"] and tally["replays"] == len(paths) * len(CASES), "MISSING_ACCOUNT")
    require(all(len(v) == len(DAYS) for v in paths.values()), "SAMPLE_DAYS")
    src.log("bootstrap", len(paths), "curves")
    limits = blocks(paths, pace)
    for (p, name), path in paths.items():
        row = products[p]["scores"][name]
        require(sum(path) == row["metrics"]["base"]["net"], "SAMPLE_CASH")
        row["blocks"] = limits[p, name]
        row["gate"] = grade(row["metrics"], row["blocks"], name == WALK)
        tally["positive_base"] += int(sum(path) > 0)
        tally["positive_stress"] += int(row["metrics"]["stress"]["net"] > 0)
        for step in ("economic", "executable", "individual", "family", "strong"):
            tally[step] += int(row["gate"][step])
    return dict(totals=tally, products=products)


def run(check=False):
    data = assemble(True)
    stats = read(HERE / "collection.json")["coverage"]
    pace = src.Pacer()
    require(audit(data, stats, pace) == read(HERE / "projection-check.json"), "MISSING_AUDIT")
    scores = evaluate(data, pace)
    compare(scores["products"])
    publish(OUTPUT, scores, check)
    print(scores["totals"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
