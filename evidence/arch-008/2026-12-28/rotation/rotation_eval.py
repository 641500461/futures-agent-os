"""Predefined account and paired outcome screens. Never use a later opportunity to fill an earlier refusal."""

from __future__ import annotations

import argparse
from collections import Counter
from rotation_rules import HERE, YEARS, PRODUCTS, PRIMARY, TIERS, PAIRS, META, fixed, publish, require, src
from rotation_source import history
from rotation_walk import MODES, panel, plan
from spread_account import operate, identity
from spread_eval import validate_book
from spread_statistics import grade
from focus_eval import evaluate_one, curve, resample, BOTH, DESIGN

RESULT = HERE / "evaluation.json.gz"
require(all(META[k] == DESIGN[k] for k in ("draws", "widths", "wider")), "RESAMPLING")
require(tuple(META["costs"]) == BOTH and META["walk"] == len(MODES) * len(PRODUCTS), "STUDY")
PAIRED = META["pairs"] * len(BOTH)


def classify(row, blocks, adaptive=False):
    """Retain the previous gates including execution checks. Concentration cannot be hidden by a positive total."""
    m = row["metrics"]
    g = grade(m, blocks, adaptive)
    g["separate"] = all(m[c]["after_year"] > 0 and m[c]["ex3"] > 0 for c in BOTH)
    g["both"] = all(m[c]["after_both"] > 0 for c in BOTH)
    g["prior_economic"] = g["executable"] and g["separate"]
    g["strict_economic"] = g["prior_economic"] and g["both"]
    g["full"] = g["strict_economic"] and g["strong"]
    if not g["separate"]:
        g["failed"].append("separate")
    if not g["both"]:
        g["failed"].append("both")
    require(g["full"] == (not g["failed"]), "GRADE")
    return g


def accounts(p):
    return [identity(*pair) for pair in fixed(p)] + list(MODES)


def label(p):
    return identity(PRIMARY[p] if p in PRIMARY else "X", TIERS[p])


def args(p, name, recent=False):
    if name in MODES:
        return dict(policy=plan(p, name))
    key, limit = name.split("-")
    pair = (key, int(limit))
    require(pair in fixed(p), "REGISTERED")
    if recent:
        return dict(policy={y: pair for y in YEARS[2:]})
    return dict(key=key, tier=pair[1])


def replay(x, p, name, case, recent=False, journal=None):
    b = operate(x, case, **args(p, name, recent), journal=journal)
    validate_book(b, case)
    require(not b.incomplete, "UNPRICEABLE")
    return b


def difference(left, right):
    """Keep simultaneous date effects paired even if the entry moved or the holding period changed."""
    require(left.days == right.days, "CONTRAST_DATES")
    ledger = [{v.begin: v for v in book.orders} for book in (left, right)]
    a, b = ledger
    require((len(a), len(b)) == (len(left.orders), len(right.orders)), "SINGLE_ENTRY")
    tally = Counter()
    effects = []
    for i in sorted(a.keys() | b.keys()):
        if i in a and i in b:
            x, y = a[i], b[i]
            require(x.months == y.months, "MISMATCHED_DELIVERY")
            if x.side != y.side:
                status = "opposite"
            elif x.leg.start != y.leg.start:
                status = "retimed"
            elif x.leg.end != y.leg.end or x.priced != y.priced:
                status = "repriced"
            else:
                status = "same"
        else:
            status = "added" if i in b else "lost"
        original = a[i].priced.net if i in a else 0
        final = b[i].priced.net if i in b else 0
        tally[status] += 1
        tally[status + "_net"] += final - original
        if status != "same":
            effects.append((left.days[i], status, original, final))
    path = [x - y for x, y in zip(right.net, left.net, strict=True)]
    years = Counter()
    for date, amount in zip(left.days, path, strict=True):
        years[date[:4]] += amount
    values = [v - u for d, t, u, v in effects]
    delta = sum(path)
    require(delta == sum(values) == sum(years.values()) == right.cash - left.cash, "INCREMENT")
    return dict(
        counts=tally,
        effects=effects,
        delta=delta,
        annual=years,
        ex3=delta - sum(sorted((v for v in values if v > 0), reverse=True)[:3]),
        after_year=delta - max(0, max(years.values())),
        trades=len(b) - len(a),
        costs=sum(right.metric[k] - left.metric[k] for k in ("fee", "slip")),
        gross=right.metric["gross"] - left.metric["gross"],
        dd=right.metric["dd"] - left.metric["dd"],
    ), path


def evaluate(data, pace):
    results = {}
    paths = {}
    contrasts = {}
    pair_paths = {}
    tally = Counter()
    for p in PRODUCTS:
        x = panel(data, p)
        records = {}
        scores = {}
        for name in accounts(p):
            action = args(p, name)
            row, books = evaluate_one(x, action.get("key", name), action.get("tier"), action.get("policy"), tally)
            scores[name] = row
            records[name] = books
            paths[p, name] = curve(books["base"])
            pace.pace()
        results[p] = scores
        changes = {}
        for first, second in PAIRS[p]:
            name = first + "_" + second
            changes[name] = {}
            for case in BOTH:
                a, b = (records[identity(k, TIERS[p])][case] for k in (first, second))
                change, cash = difference(a, b)
                require(change["delta"] == change["gross"] - change["costs"], "COST_DELTA")
                changes[name][case] = change
                pair_paths[p, name, case] = cash
        contrasts[p] = changes
        pace.pace()
    bounds = resample(paths, META["accounts"], pace=pace)
    paired = resample(pair_paths, PAIRED, pace=pace)
    for (p, k), block in bounds.items():
        row = results[p][k]
        row.update(blocks=block, screen=classify(row, block, k in MODES))
    for (p, k, c), block in paired.items():
        row = contrasts[p][k][c]
        row.update(blocks=block, corrected=bool(block and min(r["corrected"] for r in block) > 0))
    return dict(products=results, changes=contrasts, tally=tally)


def statistics(group):
    rows = list(group)

    def both(row, field):
        return all(row["metrics"][c][field] > 0 for c in BOTH)

    return dict(
        n=len(rows),
        traded=sum(bool(m["metrics"]["base"]["trades"]) for m in rows),
        profit=sum(m["metrics"]["base"]["net"] > 0 for m in rows),
        positive=sum(both(m, "net") for m in rows),
        year_and_trades_separate=sum(m["screen"]["separate"] for m in rows),
        year_then_trades=sum(m["screen"]["both"] for m in rows),
        economic=sum(m["screen"]["prior_economic"] for m in rows),
        stricter=sum(m["screen"]["strict_economic"] for m in rows),
        corrected=sum(bool(m["blocks"]) and min(r["corrected"] for r in m["blocks"]) > 0 for m in rows),
        passed=sum(m["screen"]["full"] for m in rows),
    )


def run(check=False):
    results = evaluate(history(), src.Pacer())
    publish(RESULT, results, check)
    print("accounts", statistics(m for a in results["products"].values() for m in a.values()))
    pairs = [q for v in results["changes"].values() for bycost in v.values() for q in bycost.values()]
    print(
        "pairs",
        len(pairs),
        "positive",
        sum(m["delta"] > 0 for m in pairs),
        "corrected",
        sum(m["corrected"] for m in pairs),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
