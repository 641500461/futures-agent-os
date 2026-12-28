"""Evaluate the frozen research grid, not a search over the realized winners."""

from __future__ import annotations

import argparse
from collections import Counter

from five_rules import (
    HERE,
    PLAN,
    PREV,
    PRODUCTS,
    TIERS,
    PRIMARY,
    PAIRS,
    CASES,
    YEARS,
    DAYS,
    old,
    src,
    publish,
    read,
    require,
)
from five_source import archive
from five_train import frozen
from five_book import accounts, panel, operate, measure, policy, identity, verified_history
from rotation_walk import panel as original_panel
from rotation_source import history as original_history
from rotation_eval import replay as original_replay, difference, classify
from focus_eval import curve, resample, DESIGN, BOTH

RESULT = HERE / "evaluation.json.gz"
FAMILY = 2 * len(list(accounts()))
PAIR_FAMILY = 2 * sum(map(len, PAIRS.values()))
require(
    FAMILY == 142
    and PAIR_FAMILY == 70
    and all(DESIGN[k] == PLAN["tests"]["scenarios"][k] for k in ("wider", "widths", "draws")),
    "BOOTSTRAP_SIZE",
)
MATCH = (
    "net",
    "gross",
    "fee",
    "slip",
    "ex3",
    "breach",
    "dd",
    "annual",
    "counts",
    "trades",
    "wins",
    "over_cap",
    "exits",
    "gaps",
    "overnights",
    "margin_call",
)


def designated(p):
    return identity(PRIMARY[p], TIERS[p]) if p in PRODUCTS else "focus"


def verify_anchor(p, name, original, old_record, books):
    if p not in PRODUCTS or name == "rolling" or name not in old_record[p]:
        return 0
    k, t = name.split("-")
    require((k, int(t)) in old.fixed(p), "PRIOR_REFERENCE")
    for case, book in books.items():
        other = original_replay(original[p], p, name, case)
        require(
            book.days == other.days and book.net == other.net and len(book.orders) == len(other.orders),
            "CONTROL_POSTINGS",
        )
        for a, b in zip(book.orders, other.orders, strict=True):
            require(
                (a.key, a.side, a.begin, a.end, a.months, a.cap, a.risk, a.reserve, a.before, a.priced)
                == (b.key, b.side, b.begin, b.end, b.months, b.cap, b.risk, b.reserve, b.before, b.priced),
                "CONTROL_TRADE",
            )
        target = old_record[p][name]["metrics"][case]
        require(all(book.metric[k] == target[k] for k in MATCH), "ANCHORED_SUMMARY")
    return len(books)


def study(x, decisions, pace):
    original_data = original_history()
    original = {p: original_panel(original_data, p) for p in PRODUCTS}
    old_record = read(PREV / "evaluation.json.gz")["products"]
    results = {}
    held = {}
    paths = {}
    tally = Counter()
    for p, name in accounts():
        action = policy(p, name, decisions)
        books = {c: operate(x, action, c) for c in CASES}
        tally["controls"] += verify_anchor(p, name, original, old_record, books)
        tally["books"] += len(books)
        tally["trades"] += sum(len(b.orders) for b in books.values())
        require(books["base"].net == books["legging"].net, "SINGLE_LOT_IDENTITY")
        m = {c: measure(b, full=c in BOTH) for c, b in books.items()}
        recent = {}
        for c in BOTH:
            held[p, name, c] = books[c]
            paths[p, name, c] = curve(books[c])
            recent[c] = measure(operate(x, action, c, first=2023), True)
            if name == "rolling":
                require(recent[c] == m[c], "ROLLING_START")
        results.setdefault(p, {})[name] = dict(metrics=m, recent=recent)
        if pace:
            pace.pace()
    require(tally["controls"] == 132 and tally["books"] == len(CASES) * FAMILY // 2, "GRID_REPLAY")
    contrasts = {}
    deltas = {}
    for p in PRODUCTS:
        for u, v in PAIRS[p]:
            for c in BOTH:
                a, b = (held[p, identity(k, TIERS[p]), c] for k in (u, v))
                effects, path = difference(a, b)
                require(effects["delta"] == effects["gross"] - effects["costs"], "PAIRED_FEES")
                contrasts.setdefault(p, {}).setdefault(u + "_" + v, {})[c] = effects
                deltas[p, u + "_" + v, c] = path
    return results, contrasts, paths, deltas, dict(tally)


def verdict(row, bounds, adaptive):
    g = classify(row, bounds["base"], adaptive)
    s = row["metrics"]["stress"]
    test = bounds["stress"]
    extra = dict(
        stress_ending=all(s["annual"][str(y)] > 0 for y in YEARS[-2:]),
        restarted=all(
            row["recent"][c]["net"] > 0
            and not any(row["recent"][c][k] for k in ("breach", "margin_call", "over_cap", "incomplete"))
            for c in BOTH
        ),
        stress_individual=bool(test and min(v["low"] for v in test) > 0),
        stress_family=bool(test and min(v["corrected"] for v in test) > 0),
        stress_strong=bool(test and min(v["joint"] for v in test) > 0),
    )
    g["prior_full"] = g["full"]
    g.update(extra)
    g["failed"] += [k for k, v in extra.items() if not v]
    g["full"] = g["prior_full"] and all(extra.values())
    require(g["full"] == (not g["failed"]), "ALL_GATES")
    return g


def evaluate(check=False):
    archive()
    pace = src.Pacer()
    results, pairs, paths, deltas, tally = study(panel(verified_history()), frozen(), pace)
    print("Replay totals", tally, flush=True)
    blocks = resample(paths, FAMILY, pace)
    print("Completed account blocks", len(blocks), flush=True)
    paired = resample(deltas, PAIR_FAMILY, pace)
    for p, name in accounts():
        v = results[p][name]
        v["bounds"] = {c: blocks[p, name, c] for c in BOTH}
        v["gate"] = verdict(v, v["bounds"], name == "rolling")
    for (p, key, c), block in paired.items():
        pairs[p][key][c]["bounds"] = block
    data = dict(accounts=results, contrasts=pairs, statistics=tally, dates=[DAYS[0], DAYS[-1]])
    publish(RESULT, data, check)
    print(
        "Verified family",
        FAMILY,
        "paired",
        PAIR_FAMILY,
        "strict passes",
        sum(results[p][k]["gate"]["full"] for p, k in accounts()),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    evaluate(ap.parse_args().check)
