"""Separate raw ledgers, matched entry effects, prior controls and block inference."""

from __future__ import annotations

import argparse
from collections import Counter
from transfer_rules import (
    HERE,
    BOTH,
    STARTS,
    SPECS,
    PAIRS,
    FAMILY,
    CONTRASTS,
    SCENARIOS,
    build,
    read,
    publish,
    src,
    require,
    old,
)
from balance_eval import RESULT as PRIOR, sample, journey
from protect_book import operate, summary, identity
from protect_eval import RESULT as OLD_SINGLE, aligned, verdict
from protect_diagnostics import fill_change
from five_book import operate as single

CASH = HERE / "cash.json.gz"
RESULT = HERE / "evaluation.json.gz"
PAIR = HERE / "differences.json.gz"
DECISIONS = HERE / "copper-state.json"


def references():
    a = read(PRIOR)["accounts"]
    s = read(OLD_SINGLE)["accounts"]
    out = {}
    for n, v in SPECS.items():
        if n in a:
            z = old.SPECS[n]
            require(
                z.rules == v.rules and z.slots == v.slots and z.tier == v.tier and z.opposite == v.opposite,
                "MATCHED_RULE",
            )
            out[n] = a[n]
        elif n in ("FW", "FT", "YR"):
            out[n] = s[v.group][identity(n, v.tier)]
    require(all(k in out for k in ("AV.HS.FL.YC.one", "AV.HS.FL.YT.one", "AV.CA.HS.FL.YC.one")), "FROZEN_CONTROLS")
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
            if case in old.TESTS["names"]:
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
    require(len(changes) == 2 * len(PAIRS) and len(paths) == 2 * len(SPECS), "CALENDAR_COUNT")
    print("Reconciled", year, dict(totals), "controls", len(refs), flush=True)
    return dict(scores=scores, totals=dict(totals), controls=sorted(refs), daily=daily, paired=base), paths_net, changes


def evaluate(check=False):
    x, decisions = build(verify=True)
    publish(DECISIONS, decisions, check)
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
