"""Evaluate the registered accounts and two aligned cost scenarios per contrast."""

from __future__ import annotations

import argparse
from collections import Counter

from focus_rules import ANCHOR, DAYS, HERE, KEYS, PLAN, PRODUCTS, TIERS, YEARS, market, publish, require, src
from focus_walk import load_until, panel, policies
from spread_account import WALK, identity, metrics, operate
from spread_eval import validate_book
from spread_signals import CASES
from spread_stability import days252
from spread_statistics import synchronized, grade


RESULT = HERE / "evaluation.json.gz"
DESIGN = PLAN["inference"]
WIDTHS = tuple(DESIGN["widths"])
MATCHES = PLAN["attribution"]["comparisons"]
BOTH = ("base", "stress")
PAIR_FAMILY = len(MATCHES) * len(TIERS) * len(BOTH)
POST = YEARS[2:]
OFFSET = next(i for i, d in enumerate(DAYS) if d[:4] == str(POST[0]))


def without_best(yearly, trades):
    # Remove the best positive year only, then the three largest remaining positive trades.
    peak = max(yearly.values())
    best = min((y for y, v in yearly.items() if v == peak > 0), default=None)
    remainder = sum(yearly.values()) - max(0, peak)
    wins = sorted((v for year, v in trades if year != best and v > 0), reverse=True)
    return dict(best_year=best, after_year=remainder, after_both=remainder - sum(wins[:3]))


def concentration(book):
    m = book.metric
    by_year = [(book.days[t.begin][:4], t.priced.net) for t in book.orders]
    tail = without_best(m["annual"], by_year)
    window = days252(book.days, book.net)
    require(window["exyear"] == tail["after_year"] and sum(t for _, t in by_year) == m["net"], "CALENDAR_STRESS")
    short = sum(t.priced.net for t in book.orders if t.side < 0)
    return dict(
        **tail, rolling=window, short_net=short, long_net=m["net"] - short, ex2026=m["net"] - m["annual"]["2026"]
    )


def curve(m):
    return [0] * (len(DAYS) - len(m.net)) + m.net


def resample(paths, family, pace=None):
    # Do not silently reduce the family if two neighboring tiers have equal returns.
    require(len(paths) == family and all(len(a) == len(DAYS) for a in paths.values()), "FAMILY_SIZE")
    unique = {}
    mapping = {}
    for k, v in paths.items():
        if sum(v) > 0:
            mapping[k] = unique.setdefault(tuple(v), len(unique))
    target = {idx: values for values, idx in unique.items()}
    samples = [synchronized(target, width, DESIGN["draws"], family, DESIGN["wider"], pace=pace) for width in WIDTHS]
    return {k: [q[mapping[k]] for q in samples] if k in mapping else [] for k in paths}


def economic(row, block):
    flags = grade(row["metrics"], block, row["key"] == WALK)
    flags["exyear"] = all(row["metrics"][case]["after_year"] > 0 for case in BOTH)
    if not flags["exyear"]:
        flags["failed"].append("best_year")
    flags["passes"] = flags["exyear"] and flags["strong"]
    return flags


def evaluate_one(x, key, tier, policy, tally):
    adaptive = policy is not None
    outcomes = {}
    receipts = {}
    choices = dict(policy=policy) if adaptive else dict(key=key, tier=tier)
    for case in CASES:
        book = operate(x, case, **choices)
        validate_book(book, case)
        require(not book.incomplete, "UNPRICED_TRADE")
        m = metrics(book)
        if case in BOTH:
            m.update(concentration(book))
            receipts[case] = book
        outcomes[case] = m
        tally["cases"] += 1
        tally["trades"] += m["trades"]
    a = outcomes["base"]
    require(all(a[k] == v for k, v in outcomes["legging"].items()), "SECOND_LEG_ON_SINGLE")
    if adaptive:
        recent = {c: outcomes[c] for c in BOTH}
    else:
        recent = {}
        for c in BOTH:
            later = operate(x, c, policy={y: (key, tier) for y in POST})
            validate_book(later, c)
            recent[c] = {**metrics(later), **concentration(later)}
            tally["common_period"] += 1
    return dict(key=key, tier=tier, metrics=outcomes, recent=recent), receipts


def compare(left, right):
    require(left.days == right.days, "ALIGNMENT")
    first = {t.begin: t for t in left.orders}
    second = {t.begin: t for t in right.orders}
    keep = first.keys() & second.keys()
    gained = sorted(second.keys() - first.keys())
    lost = sorted(first.keys() - second.keys())
    require(
        all(
            first[i].side == second[i].side
            and first[i].months == second[i].months
            and first[i].end == second[i].end
            and first[i].priced == second[i].priced
            for i in keep
        ),
        "UNIT_MISMATCH",
    )
    plus = sum(second[i].priced.net for i in gained)
    minus = sum(first[i].priced.net for i in lost)
    cash = [b - a for a, b in zip(left.net, right.net, strict=True)]
    years = Counter()
    for day, v in zip(left.days, cash, strict=True):
        years[day[:4]] += v
    effects = [second[i].priced.net for i in gained] + [-first[i].priced.net for i in lost]
    require(sum(cash) == plus - minus == right.cash - left.cash == sum(effects), "PAIR_CASH")
    row = dict(
        kept=len(keep),
        added=gained,
        removed=lost,
        contribution=plus,
        foregone=minus,
        delta=sum(cash),
        annual=dict(years),
        after_year=sum(cash) - max(0, max(years.values())),
        ex3=sum(cash) - sum(sorted((v for v in effects if v > 0), reverse=True)[:3]),
    )
    return row, cash


def product(x, p, tally, paths, pair_paths, pace):
    picks, audit = policies(p, x, pace)
    accounts = {}
    records = {}
    for k in (*KEYS[p], WALK):
        for tier in (None,) if k == WALK else TIERS:
            label = WALK if k == WALK else identity(k, tier)
            row, books = evaluate_one(x, k, tier, picks if k == WALK else None, tally)
            accounts[label] = row
            records[label] = books
            paths[p, label] = curve(books["base"])
            if pace:
                pace.pace()
    pairs = {}
    for u, v in MATCHES:
        if u not in KEYS[p]:
            continue
        require(v in KEYS[p], "INVALID_PAIR")
        for tier in TIERS:
            for case in BOTH:
                tag = f"{u}-{v}-{tier}-{case}"
                pair, net = compare(records[identity(u, tier)][case], records[identity(v, tier)][case])
                pairs[tag] = dict(parent=u, child=v, tier=tier, case=case, **pair)
                pair_paths[p, tag] = net
    return dict(choices=audit, anchor=identity(*ANCHOR[p]), accounts=accounts, pairs=pairs)


def evaluate(archive, pace):
    tally = Counter()
    paths = {}
    pairs = {}
    results = {p: product(panel(archive, p), p, tally, paths, pairs, pace) for p in PRODUCTS}
    require(tally["cases"] == len(CASES) * DESIGN["family"] and tally["common_period"] == 2 * DESIGN["fixed"], "TESTS")
    for group, series, family in (("accounts", paths, DESIGN["family"]), ("pairs", pairs, PAIR_FAMILY)):
        src.log(group, len(series), "positive", sum(sum(v) > 0 for v in series.values()))
        limits = resample(series, family, pace)
        for (p, key), bounds in limits.items():
            row = results[p][group][key]
            row["blocks"] = bounds
            if group == "accounts":
                row["grade"] = economic(row, bounds)
            else:
                row["corrected"] = bool(bounds) and min(a["corrected"] for a in bounds) > 0
    return dict(products=results, tally=tally, paired_family=PAIR_FAMILY)


def run(check=False):
    data = load_until(YEARS[-1] + 1)
    result = evaluate(data, src.Pacer())
    publish(RESULT, result, check)
    for p, r in result["products"].items():
        print(market.NAMES[p], sum(a["grade"]["passes"] for a in r["accounts"].values()), "survivors")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
