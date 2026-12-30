"""Run the prespecified accounts. Evaluate cash levels and matched changes on identical calendars."""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import accumulate

from balance_rules import (
    HERE,
    PRODUCTS,
    BOTH,
    STARTS,
    RULES,
    SPECS,
    PAIRS,
    FAMILY,
    CONTRASTS,
    TESTS,
    SCENARIOS,
    build,
    read,
    publish,
    src,
    require,
)
from protect_book import operate, summary, identity
from protect_eval import RESULT as OLD_SINGLE, aligned, verdict
from protect_cross import SCOPE as OLD_GRID, STORE as OLD_SHARED
from protect_diagnostics import fill_change
from five_book import operate as single
from spread_statistics import synchronized

CASH = HERE / "cash.json.gz"
RESULT = HERE / "evaluation.json.gz"
PAIR = HERE / "differences.json.gz"


def journey(b, m):
    """Drawdown and time under water use actual daily postings, including inactive dates."""
    values = list(accumulate(b.net, initial=0))
    start = peak = duration = length = worst = 0
    low = high = reached = back = None
    monthly = Counter()
    for i, day in enumerate(b.days, 1):
        monthly[day[:7]] += b.net[i - 1]
        if values[i] >= peak:
            peak = values[i]
            start = i
            duration = 0
        else:
            duration += 1
            if peak - values[i] > worst:
                worst = peak - values[i]
                high = b.days[start - 1] if start else None
                low = day
            if duration > length:
                length = duration
                reached = b.days[start]
                back = b.days[i] if i < len(b.days) else None
    windows = [values[j] - values[j - 252] for j in range(252, len(values))]
    require(
        worst == m["dd"] and min(windows) == m["rolling"]["weakest"] and sum(monthly.values()) == m["net"], "EQUITY"
    )
    return dict(
        peak=high,
        bottom=low,
        duration=length,
        since=reached,
        return_to_high=back,
        losing=sum(v < 0 for v in windows),
        zero=sum(v == 0 for v in windows),
        months=dict(monthly),
    )


def references():
    a = read(OLD_SINGLE)["accounts"]
    b = read(OLD_SHARED)["accounts"]
    out = {}
    for n, s in SPECS.items():
        if s.group in PRODUCTS and RULES[s.group][n][-1] == "same":
            out[n] = a[s.group][identity(n, s.tier)]
        else:
            for k, t in OLD_GRID.items():
                if s.rules == t.rules and (s.slots, s.tier, s.opposite) == (t.slots, t.tier, t.opposite):
                    require(n not in out, "DUPLICATE_ORIGINAL")
                    out[n] = b[k]
    return out


def cash_panel(x, year, refs, pace):
    paths = {}
    scores = {}
    totals = Counter()
    for name, spec in SPECS.items():
        current = scores[name] = {}
        for case in SCENARIOS:
            b = operate(x, spec, case, first=year)
            m = summary(b, True)
            if spec.slots == 1 and case in TESTS["names"]:
                check = single(x, {p: (k, r) for p, k, r in spec.rules}, case, first=year)
                require(
                    b.days == check.days and b.net == check.net and b.cash == check.cash and b.orders == check.orders,
                    "TWO_ENGINES",
                )
                totals["parallel_ledger"] += 1
            if name in refs:
                original = refs[name]["metrics" if year == 2021 else "recent"][case]
                require(all(m[k] == v for k, v in original.items()), "EXACT_CONTROL_" + name)
                totals["previous"] += 1
            if case in BOTH:
                paths[name, case] = b
            current[case] = m
            totals.update(books=1, fills=m["trades"])
        if pace:
            pace.pace()
    paths_net = {key: b.net for key, b in paths.items()}
    changes = {}
    base = {}
    for group, a, b in PAIRS:
        key = a + ">" + b
        base[key] = {"question": group, "from": a, "to": b}
        for c in BOTH:
            first, last = paths[a, c], paths[b, c]
            diff, net = aligned(first, last)
            decomp = fill_change(first, last)
            require(diff["delta"] == decomp["delta"] == diff["gross"] - diff["costs"], "PAIRED_FEES")
            diff["change"] = decomp
            base[key][c] = diff
            changes[key, c] = net
    daily = {n: {c: dict(net=paths[n, c].net, journey=journey(paths[n, c], scores[n][c])) for c in BOTH} for n in SPECS}
    require(len(changes) == CONTRASTS and len(paths) == 2 * len(SPECS), "CALENDAR_COUNT")
    print("Reconciled", year, dict(totals), "controls", len(refs), flush=True)
    return dict(scores=scores, totals=dict(totals), controls=sorted(refs), daily=daily, paired=base), paths_net, changes


def sample(paths, family, pace):
    size = len(next(iter(paths.values())))
    require(all(len(path) == size for path in paths.values()) and size in (1446, 961), "ALIGNMENT")
    cache = {}
    keys = {}
    for k, v in paths.items():
        if sum(v) > 0:
            keys[k] = cache.setdefault(tuple(v), len(cache))
    unique = {j: s for s, j in cache.items()}
    blocks = [synchronized(unique, w, TESTS["draws"], family, TESTS["wider"], pace=pace) for w in TESTS["widths"]]
    return {k: [z[keys[k]] for z in blocks] if k in keys else [] for k in paths}


def evaluate(check=False):
    x, _ = build(verify=True)
    refs = references()
    pace = src.Pacer()
    funds = {}
    series = {}
    for y in STARTS:
        cash, paths, changes = cash_panel(x, y, refs, pace)
        funds[str(y)] = cash
        series[y] = paths, changes
    publish(CASH, funds, check)
    bounds = {}
    pairs = {}
    for y in STARTS:
        bounds[y] = sample(series[y][0], FAMILY, pace)
        print("Level intervals", y, FAMILY, flush=True)
        effects = sample(series[y][1], CONTRASTS, pace)
        paired = funds[str(y)]["paired"]
        for (key, c), v in effects.items():
            paired[key][c]["bounds"] = v
        pairs[str(y)] = paired
        print("Difference intervals", y, CONTRASTS, flush=True)
    out = {}
    for n in SPECS:
        v = dict(
            metrics=funds["2021"]["scores"][n],
            recent=funds["2023"]["scores"][n],
            bounds={c: bounds[2021][n, c] for c in BOTH},
            recent_bounds={c: bounds[2023][n, c] for c in BOTH},
        )
        v["gate"] = verdict(v)
        out[n] = v
    publish(RESULT, dict(accounts=out, family=FAMILY, contrast_family=CONTRASTS), check)
    publish(PAIR, pairs, check)
    print(
        "Nonstatistical and all gates",
        sum(q["gate"]["cost_and_tail"] for q in out.values()),
        sum(q["gate"]["full"] for q in out.values()),
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
