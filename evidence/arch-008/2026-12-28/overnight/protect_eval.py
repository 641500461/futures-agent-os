"""Full and independent flat-start accounts, aligned paired differences and synchronized calendar resampling."""

from __future__ import annotations

import argparse
from collections import Counter

from protect_rules import HERE, PREV, PAIRS, TIERS, CASES, DAYS, PLAN, src, publish, read, require
from protect_book import SPECS, SCENARIOS, CHALLENGES, POOLS, FIVE, identity, panel, operate, summary
from protect_source import archive
from five_book import operate as single
from five_eval import MATCH, verdict as previous
from rotation_eval import difference
from spread_statistics import synchronized

DESIGN = PLAN["tests"]["scenarios"]
BOTH = ("base", "stress")
STARTS = (2021, 2023)
ENTRY_COMP = read(HERE / "diagnostics.json")["portfolio_contrasts"]
FAMILIES = {
    "accounts": len(SPECS) * 2,
    "products": 2 * sum(map(len, PAIRS.values())),
    "portfolios": len(ENTRY_COMP) * 2,
}
require(
    FAMILIES == dict(accounts=178, products=76, portfolios=128) and DESIGN["widths"] == [10, 20, 40], "DENOMINATORS"
)
RESULT = HERE / "evaluation.json.gz"
LEDGER = HERE / "cash-results.json.gz"


def aligned(a, b):
    """Credit the whole cash difference, including seats which become available on later days."""
    require(a.days == b.days, "ALIGNED_CASH")
    changes = [v - u for u, v in zip(a.net, b.net, strict=True)]
    annual = Counter()
    for d, n in zip(a.days, changes, strict=True):
        annual[d[:4]] += n
    by_entry = Counter()
    for book, sign in ((a, -1), (b, 1)):
        for t in book.orders:
            by_entry[t.begin] += sign * t.priced.net
    net = sum(changes)
    require(net == sum(by_entry.values()) == sum(annual.values()) == b.cash - a.cash, "CHANGES")
    return dict(
        delta=net,
        annual=annual,
        ex3=net - sum(sorted((n for n in by_entry.values() if n > 0), reverse=True)[:3]),
        after_year=net - max(0, max(annual.values())),
        trades=len(b.orders) - len(a.orders),
        costs=sum(b.metric[k] - a.metric[k] for k in ("fee", "slip")),
        gross=b.metric["gross"] - a.metric["gross"],
        dd=b.metric["dd"] - a.metric["dd"],
    ), changes


def check_single(x, spec, c, year, b, original):
    """Run an independent allocation and ledger. Also compare shared historical rules with prior round."""
    if spec.slots != 1 or c not in CASES:
        return 0, 0
    a = single(x, {p: (k, tier) for p, k, tier in spec.rules}, c, first=year)
    require(b.days == a.days and b.net == a.net and b.orders == a.orders and b.cash == a.cash, "REFERENCE_LEDGER")
    name = spec.name
    if spec.group in POOLS:
        if name != "anchor-one":
            return 1, 0
        name = "anchor"
    if name not in original[spec.group] or (year == 2023 and c not in BOTH):
        return 1, 0
    row = original[spec.group][name]["recent" if year == 2023 else "metrics"][c]
    require(all(b.metric[k] == row[k] for k in MATCH), "OLD_RESULTS")
    return 1, 1


def study(x, year, original, pace=None):
    held = {}
    rows = {}
    totals = Counter()
    paths = {k: {} for k in FAMILIES}
    for (p, n), spec in SPECS.items():
        results = {}
        for c in SCENARIOS:
            b = operate(x, spec, c, first=year)
            same, prior = check_single(x, spec, c, year, b, original)
            totals.update(books=1, trades=len(b.orders), single=same, prior=prior)
            results[c] = summary(b, c in BOTH)
            if c in BOTH:
                held[p, n, c] = b
                paths["accounts"][p, n, c] = b.net
            if c == "legging":
                require(results["base"]["net"] == results[c]["net"], "SINGLE_LEG")
        rows.setdefault(p, {})[n] = results
        if pace:
            pace.pace()
    expected = len(CASES) if year == 2021 else 2
    require(
        totals["books"] == 89 * 17 and totals["single"] == 682 and totals["prior"] == 17 * expected, "LEDGER_CONTROLS"
    )
    pairs = {}
    for p, groups in {**PAIRS, FIVE: ENTRY_COMP}.items():
        for left, right in groups:
            for c in BOTH:
                a, b = (held[p, t if p == FIVE else identity(t, TIERS[p]), c] for t in (left, right))
                effect, delta = aligned(a, b)
                if p != FIVE:
                    full, check = difference(a, b)
                    require(check == delta and all(full[k] == v for k, v in effect.items()), "TRADE_MATCH")
                    effect = full
                require(effect["delta"] == effect["gross"] - effect["costs"], "PAIR_FEES")
                key = left + "_" + right
                pairs.setdefault(p, {}).setdefault(key, {})[c] = effect
                paths["portfolios" if p == FIVE else "products"][p, key, c] = delta
    require({k: len(v) for k, v in paths.items()} == FAMILIES, "UNIVERSE")
    return dict(accounts=rows, contrasts=pairs, totals=totals), paths


def sample(paths, family, n, pace=None):
    """Identical dates on each run. No prefix padding. Skip nonpositive sums but count every hypothesis."""
    require(len(paths) == family and all(len(seq) == n for seq in paths.values()), "NO_PADDING")
    cache = {}
    refs = {}
    for key, seq in paths.items():
        if sum(seq) > 0:
            refs[key] = cache.setdefault(tuple(seq), len(cache))
    unique = {i: seq for seq, i in cache.items()}
    experiments = [
        synchronized(unique, w, DESIGN["draws"], family, DESIGN["wider"], pace=pace) for w in DESIGN["widths"]
    ]
    return {k: [r[refs[k]] for r in experiments] if k in refs else [] for k in paths}


def healthy(m):
    return not any(m[k] for k in ("breach", "margin_call", "over_cap", "incomplete", "margin_days", "cohort_over"))


def verdict(row):
    a = row["metrics"]
    z = row["recent"]
    standard = {k: a[k] for k in CASES}
    g = previous(dict(metrics=standard, recent=z), row["bounds"], False)
    extra = {
        "joint_funding": all(healthy(a[k]) for k in CASES if k != "reverse"),
        "other_entries": all(a[k]["net"] > 0 and healthy(a[k]) for k in CHALLENGES),
        "restart_tail": all(z[k]["after_both"] > 0 and healthy(z[k]) for k in BOTH),
    }
    for level, col in (("individual", "low"), ("family", "corrected"), ("strong", "joint")):
        extra["restart_" + level] = all(
            len(b := row["recent_bounds"][k]) == 3 and min(t[col] for t in b) > 0 for k in BOTH
        )
    g["prior_five"] = g["full"]
    g["cost_and_tail"] = all(g[k] for k in ("strict_economic", "stress_ending", "restarted")) and all(
        extra[k] for k in ("joint_funding", "other_entries", "restart_tail")
    )
    g.update(extra)
    g["failed"] += [k for k, v in extra.items() if not v]
    g["full"] = g["prior_five"] and all(extra.values())
    require(g["full"] == (not g["failed"]) and (not g["full"] or g["cost_and_tail"]), "VERDICT")
    return g


def run_books(check=False):
    archive()
    x = panel()
    prior = read(PREV / "evaluation.json.gz")["accounts"]
    pace = src.Pacer()
    ledgers = {}
    paths = {}
    for year in STARTS:
        per_year, paths[year] = study(x, year, prior, pace)
        ledgers[str(year)] = per_year
        print("Validated cash", year, dict(per_year["totals"]), flush=True)
    publish(LEDGER, ledgers, check)
    return ledgers, paths


def evaluate(check=False):
    ledgers, paths = run_books(check)
    pace = src.Pacer()
    bounds = {}
    for year in STARTS:
        n = sum(d[:4] >= str(year) for d in DAYS)
        out = bounds[year] = {}
        for group, family in FAMILIES.items():
            out[group] = sample(paths[year][group], family, n, pace)
            print("Verified", year, n, group, family, flush=True)
    record = {}
    for p, name in SPECS:
        entry = dict(
            metrics=ledgers["2021"]["accounts"][p][name],
            recent=ledgers["2023"]["accounts"][p][name],
            bounds={c: bounds[2021]["accounts"][p, name, c] for c in BOTH},
            recent_bounds={c: bounds[2023]["accounts"][p, name, c] for c in BOTH},
        )
        entry["gate"] = verdict(entry)
        record.setdefault(p, {})[name] = entry
    pairs = {}
    for year in STARTS:
        items = ledgers[str(year)]["contrasts"]
        for group in ("products", "portfolios"):
            for (p, key, c), v in bounds[year][group].items():
                items[p][key][c]["bounds"] = v
        pairs[str(year)] = items
    publish(
        RESULT,
        dict(accounts=record, contrasts=pairs, families=FAMILIES, totals={k: v["totals"] for k, v in ledgers.items()}),
        check,
    )
    print("Full", sum(record[p][name]["gate"]["full"] for p, name in SPECS), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    evaluate(ap.parse_args().check)
