"""Secondary factorial study after the planned screen. Outcomes have no effect on the original accounts."""

from __future__ import annotations

import argparse
from itertools import product
from statistics import median
from collections import defaultdict

from protect_rules import HERE, PP, CU, HOG, CF, Y, PRODUCTS, TIERS, IDEAS, BOOKS, DAYS, read, publish, require, src
from protect_book import Spec, FIVE, SCENARIOS, SPECS, panel, operate, summary
from protect_eval import RESULT, STARTS, BOTH, sample, verdict, healthy
from protect_diagnostics import leg_totals
from protect_missed import analyze

PLAN = read(HERE / "cross-plan.json")
AXES = ("pp", "cu", "hog", "slots")
GRIDS = tuple(product(*(PLAN["axes"][q] for q in AXES)))
CONTROL = {key: "focus-" + key.split("-")[-1] for key in PLAN["matches"]}
FAMILY = 2 * (len(SPECS) + len(GRIDS) - len(CONTROL))
STORE = HERE / "cross-results.json.gz"
FUNDED = HERE / "cross-cash.json.gz"
ATTR = HERE / "cross-attribution.json.gz"
require(
    PRODUCTS == (PP, CU, HOG, CF, Y) == tuple(PLAN["products"]) and len(set(GRIDS)) == 72 and FAMILY == 316,
    "CROSS_PLAN",
)


def assemble(config):
    pp, cu, hog, slot = config
    count, lim, opposite = BOOKS["books"][slot]
    rules = tuple((p, key, TIERS[p]) for p, key in zip(PRODUCTS, (pp, cu, hog, *PLAN["fixed"]), strict=True))
    require(lim == 5000 and all(key in IDEAS[p] for p, key, t in rules), "CROSS_RULES")
    return Spec(FIVE, "-".join(config), rules, count, lim, opposite)


SCOPE = {"-".join(g): assemble(g) for g in GRIDS}
require(
    PLAN["probe"] in SCOPE and all(SCOPE[n].rules == SPECS[FIVE, ctrl].rules for n, ctrl in CONTROL.items()),
    "REFERENCE",
)


def contrasts():
    """A single changed axis. Include both sides regardless of their P&L."""
    for i, axis in enumerate(AXES):
        for u, v in PLAN["comparisons"][axis]:
            for g in GRIDS:
                if g[i] == u:
                    yield axis, u, v, "-".join(g), "-".join((*g[:i], v, *g[i + 1 :]))


def study(x, original, first, pace):
    paths = {}
    out = {}
    for (p, n), spec in SPECS.items():
        for c in BOTH:
            b = operate(x, spec, c, first=first)
            target = original[p][n]["metrics" if first == 2021 else "recent"][c]
            require(summary(b, True) == target, "REBUILD_PARENT")
            paths[p, n, c] = b.net
        if pace:
            pace.pace()
    for n, spec in SCOPE.items():
        scores = out[n] = {}
        for c in SCENARIOS:
            b = operate(x, spec, c, first=first)
            m = scores[c] = summary(b, c in BOTH)
            if n in CONTROL:
                require(m == original[FIVE][CONTROL[n]]["metrics" if first == 2021 else "recent"][c], "ANCHOR_CROSS")
                if c in BOTH:
                    require(b.net == paths[FIVE, CONTROL[n], c], "IDENTICAL_CALENDAR")
            elif c in BOTH:
                paths["extra", n, c] = b.net
        if pace:
            pace.pace()
    require(len(paths) == FAMILY, "CROSS_FAMILY")
    return out, paths


def evaluate(check=False):
    original = read(RESULT)["accounts"]
    pace = src.Pacer()
    x = panel()
    scored = {}
    paths = {}
    for y in STARTS:
        scored[str(y)], paths[y] = study(x, original, y, pace)
        print("Secondary", y, len(scored[str(y)]), len(paths[y]), flush=True)
    publish(FUNDED, scored, check)
    all_bounds = {}
    for y in STARTS:
        values = sample(paths[y], FAMILY, sum(day[:4] >= str(y) for day in DAYS), pace)
        matches = 0
        for (p, n, c), b in values.items():
            if p == "extra":
                continue
            old = original[p][n]["bounds" if y == 2021 else "recent_bounds"][c]
            require(
                len(old) == len(b)
                and all(
                    r["corrected"] <= a["corrected"] and r == dict(a, corrected=r["corrected"])
                    for a, r in zip(old, b, strict=True)
                ),
                "CORRECTION_ONLY",
            )
            matches += 1
        require(matches == 178, "CORRECTION_SIZE")
        all_bounds[str(y)] = {
            p: {n: {c: values[p, n, c] for c in BOTH} for m, n in SPECS if m == p} for p in (*PRODUCTS, "first2", FIVE)
        }
        all_bounds[str(y)]["extra"] = {
            n: {c: values["extra", n, c] if n not in CONTROL else values[FIVE, CONTROL[n], c] for c in BOTH}
            for n in SCOPE
        }
        print("Block intervals", y, FAMILY, flush=True)
    out = {}
    for n in SCOPE:
        row = dict(
            metrics=scored["2021"][n],
            recent=scored["2023"][n],
            bounds=all_bounds["2021"]["extra"][n],
            recent_bounds=all_bounds["2023"]["extra"][n],
        )
        row["gate"] = verdict(row)
        out[n] = row
    publish(STORE, dict(family=FAMILY, accounts=out, all_bounds=all_bounds), check)
    print(
        "Cross study",
        len(out),
        "controls",
        len(CONTROL),
        "historical screens passed",
        sum(v["gate"]["full"] for v in out.values()),
        flush=True,
    )


def attribution(x, n, y, c, m, pace):
    spec = SCOPE[n]
    b = operate(x, spec, c, first=y)
    require(summary(b, True) == m, "MATCH_START")
    extra = {}
    for p in PRODUCTS:
        other = operate(x, spec.without(p), c, first=y)
        mt = summary(other, True)
        income = leg_totals(t for t in b.orders if t.products == (p,))
        extra[p] = dict(
            trades=income["trades"],
            net=income["net"],
            jump=income["jump"],
            without=mt["net"],
            without_dd=mt["dd"],
            without_tail=mt["after_both"],
            without_clean=healthy(mt),
            replacement=mt["net"] - m["net"] + income["net"],
        )
    require(sum(a["net"] for a in extra.values()) == m["net"], "CROSS_ATTRIBUTION")
    if pace:
        pace.pace()
    missed = analyze(x, spec, y, c, m)
    robust = all(a["without"] > 0 and a["without_clean"] for a in extra.values())
    return dict(parts=extra, skips=missed, resilient=robust)


def sensitivity(values, attrs):
    """Report every pair. Adjacent portfolios are dependent, with no claim of independent counts."""
    bins = defaultdict(list)
    results = []
    for axis, u, v, a, b in contrasts():
        left, right = values[a], values[b]
        require(left["first"] == right["first"] and left["last"] == right["last"], "MATCH_DATES")
        diff = {k: right[k] - left[k] for k in ("net", "after_both", "dd", "breach", "trades", "fee", "slip", "gross")}
        diff["exhog"] = attrs[b]["parts"][HOG]["without"] - attrs[a]["parts"][HOG]["without"]
        diff["missed"] = attrs[b]["skips"]["minimum"] - attrs[a]["skips"]["minimum"]
        require(diff["net"] == diff["gross"] - diff["fee"] - diff["slip"], "COST_BRIDGE")
        results.append(dict(axis=axis, left=a, right=b, **diff))
        bins[axis, u, v].append(diff)
    summary_rows = []
    for (axis, u, v), group in bins.items():

        def mids(k):
            seq = [d[k] for d in group]
            return dict(
                median=median(seq),
                lo=min(seq),
                hi=max(seq),
                up=sum(x > 0 for x in seq),
                flat=seq.count(0),
                down=sum(x < 0 for x in seq),
            )

        require(len(group) * len(PLAN["axes"][axis]) == len(SCOPE), "MATCHED_VARIANTS")
        summary_rows.append(
            dict(axis=axis, source=u, target=v, count=len(group), differences={k: mids(k) for k in group[0]})
        )
    require(len(summary_rows) == 8 and len(results) == 186, "CROSS_PAIR_COUNT")
    return dict(pairs=results, groups=summary_rows)


def explain(check=False):
    x = panel()
    pace = src.Pacer()
    cash = read(FUNDED)
    out = {}
    for y in STARTS:
        bucket = out[str(y)] = {}
        for c in BOTH:
            amounts = {n: m[c] for n, m in cash[str(y)].items()}
            details = {}
            for n, m in amounts.items():
                details[n] = attribution(x, n, y, c, m, pace)
                pace.pace()
            bucket[c] = dict(details=details, **sensitivity(amounts, details))
            print("Secondary exclusions", y, c, len(amounts), flush=True)
    publish(ATTR, out, check)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--explain", action="store_true")
    a.add_argument("--check", action="store_true")
    args = a.parse_args()
    (explain if args.explain else evaluate)(args.check)
