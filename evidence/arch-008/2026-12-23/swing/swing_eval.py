"""Full path reporting, prefix choices and diagnostics are deliberately separate."""

from __future__ import annotations
import argparse
from collections import Counter

from swing_base import HERE, START, PRODUCTS, SCOPES, CASES, src, require, read, publish
from swing_book import FIXED, operate, summary
from swing_fit import schedule_of, trained_for, TARGETS
from swing_rules import POOLS
from swing_tape import read_product
from swing_statistics import EXTRA, display_key, pool_pnl, resample, screening, stage_test
from swing_timing import compare

EVALUATION = HERE / "evaluation.json.gz"
TIMING = HERE / "timing.json"
MIX = (*EXTRA, "stage")
METHODS = ("own", "external", "stage")


def names(p):
    return POOLS[p] + MIX


def get_studies():
    return {y: read(trained_for(y)) for y in TARGETS}


def paths(p, frames, method, scope, frozen):
    if method in METHODS:
        selection = schedule_of(p, scope, method, frozen)
        subset = [r for r in frames if r.year >= min(selection)]
    else:
        selection = method
        subset = frames
    return {c: operate(p, subset, selection, scope, c) for c in CASES}


def evaluate(p, frames, scope, frozen, pools, pace):
    trials = {}
    for method in names(p):
        style = method if method in MIX else "fixed"
        ledgers = paths(p, frames, method, scope, frozen)
        metrics = {c: summary(book) for c, book in ledgers.items()}
        main = ledgers["base"]
        trials[method] = item = dict(metrics=metrics)
        if method in METHODS:
            item["choices"] = {str(k): v for k, v in schedule_of(p, scope, method, frozen).items()}
        if method == "stage":
            item["stage"] = stage_test(ledgers, metrics, scope, item["choices"]["2024"])
        else:
            bounds = resample(p, scope, method, style, main.net)
            item["bounds"] = bounds
            item["gate"] = screening(metrics, scope, style, bounds)
        if method in MIX:
            for c, book in ledgers.items():
                pools[method][c].update(dict(zip(book.days, book.net, strict=True)))
        pace.pace()
    return dict(
        trials=trials,
        exploratory=display_key(p, trials),
        controls={r: {c: summary(operate(p, frames, r, scope, c)) for c in ("base", "stress")} for r in FIXED},
    )


def complement(raw):
    summary_set = {}
    for sc, products in raw.items():
        summaries = {}
        for kind in ("fixed", "consensus", "own", "external", "stage"):
            count = Counter()
            for p, book in products.items():
                for rule in POOLS[p] if kind == "fixed" else [kind]:
                    count["total"] += 1
                    t = book["trials"][rule]
                    results = t["metrics"]
                    base = results["base"]
                    count["traded"] += int(base["trades"] > 0)
                    for name in ("gross", "net"):
                        count[name] += int(base[name] > 0)
                    count["stress"] += int(results["stress"]["net"] > 0)
                    count["base_and_stress"] += int(min(base["net"], results["stress"]["net"]) > 0)
                    count["base_stress_delay"] += int(min(results[c]["net"] for c in ("base", "stress", "delay")) > 0)
                    count["ex3"] += int(base["ex3"] > 0)
                    if kind == "stage":
                        count["chosen"] += int(bool(t["stage"]["key"]))
                        for k in ("validation", "diagnostic"):
                            count[k] += int(t["stage"][k])
                    else:
                        for k in ("pre", "nominal", "family", "strong"):
                            count[k] += int(t["gate"][k])
            summaries[kind] = dict(count)
        summary_set[sc] = summaries
    return summary_set


def combined(pools, results):
    output = {}
    for scope in SCOPES:
        output[scope] = {}
        for method in MIX:
            first = {"stage": 2024, "consensus": 2021}.get(method, 2023)
            book = {}
            for case in CASES:
                one = pool_pnl(pools[scope][method][case], first, len(PRODUCTS) * START)
                contributions = {p: results[scope][p]["trials"][method]["metrics"][case]["net"] for p in PRODUCTS}
                require(sum(contributions.values()) == one["net"], "FUNDING_POOL")
                top = max(contributions, key=contributions.get)
                one.update(
                    top=top,
                    other=one["net"] - contributions[top],
                    contributors=sum(n > 0 for n in contributions.values()),
                )
                book[case] = one
            output[scope][method] = book
    return output


def run(check):
    frozen = get_studies()
    results = {q: {} for q in SCOPES}
    pools = {q: {m: {c: Counter() for c in CASES} for m in MIX} for q in SCOPES}
    pace = src.Pacer()
    for p in PRODUCTS:
        rows = read_product(p)
        for scope in SCOPES:
            results[scope][p] = evaluate(p, rows, scope, frozen, pools[scope], pace)
        print("reconciled", p, flush=True)
    totals = complement(results)
    output = dict(results=results, pools=combined(pools, results), summary=totals)
    publish(EVALUATION, output, check)
    print("scored", totals, flush=True)


def timing(check):
    results = read(EVALUATION)["results"]
    test = {scope: {} for scope in SCOPES}
    pace = src.Pacer()
    for p in PRODUCTS:
        frames = read_product(p)
        for scope in SCOPES:
            head = results[scope][p]
            entries = head["trials"]
            selected = {head["exploratory"], entries["stage"]["stage"]["key"]}
            selected.update(k for k in POOLS[p] if entries[k]["gate"]["pre"])
            test[scope][p] = {
                key: compare(p, scope, frames, key, entries[key]["metrics"]["base"], pace=pace)
                for key in POOLS[p]
                if key in selected
            }
        pace.pace()
    publish(TIMING, test, check)
    print("timing controls", sum(len(v) for b in test.values() for v in b.values()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--timing", action="store_true")
    options = parser.parse_args()
    (timing if options.timing else run)(options.check)
