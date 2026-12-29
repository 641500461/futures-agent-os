"""Reconcile legacy controls, settle all accounts, then run paired calendar block inference."""

from __future__ import annotations
import argparse
from collections import Counter
import json

from quality_rules import HERE, BOTH, STARTS, SPECS, PAIRS, CASES, TESTS, EXTRA, build, read, publish, src, require
from quality_book import operate, measure
from size_book import operate as legacy
from quality_rules import CROSS, PREV, scope
from balance_eval import sample, journey, TESTS as SAMPLER
from protect_eval import aligned, verdict, healthy
from protect_diagnostics import fill_change

PRIOR = PREV / "evaluation.json.gz"

FAMILY = TESTS["account_family"]
CONTRASTS = TESTS["difference_family"]
require(
    [SAMPLER[k] for k in ("widths", "draws", "wider")] == [TESTS[k] for k in ("widths", "draws", "wide")], "SAMPLER"
)
CASH = HERE / "cash.json.gz"
RESULT = HERE / "evaluation.json.gz"
PAIR = HERE / "differences.json.gz"
CONTROLS = {n: scope(n) for n in CROSS}


def readback(data):
    return json.loads(json.dumps(data))


def evaluate_gate(v):
    gate = verdict(v)
    more = {
        case: all(v[period][case]["net"] > 0 and healthy(v[period][case]) for period in ("metrics", "recent"))
        for case in EXTRA["additional"]
    }
    gate["transfer_full"] = gate["full"]
    gate["transfer_cost_and_tail"] = gate["cost_and_tail"]
    gate.update(more)
    gate["failed"] += [c for c, ok in more.items() if not ok]
    for k in ("cost_and_tail", "full"):
        gate[k] = gate[k] and all(more.values())
    require(gate["full"] == (not gate["failed"]), "GATE")
    return gate


def cash_panel(x, year, refs, pace, names=SPECS, comparisons=PAIRS, controls=CONTROLS):
    paths = {}
    scores = {}
    totals = Counter()
    for name in names:
        current = scores[name] = {}
        for case in CASES:
            b = operate(x, name, case, first=year)
            m = measure(b)
            if name in controls:
                key = controls[name]
                original = refs[key]["metrics" if year == 2021 else "recent"][case]
                check = legacy(x, key, case, first=year)
                require(
                    check.cash == b.cash
                    and check.orders == b.orders
                    and check.net == b.net
                    and readback(m) == original,
                    "REFERENCE_" + name,
                )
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
    for group, a, b in comparisons:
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
    daily = {n: {c: dict(net=paths[n, c].net, journey=journey(paths[n, c], scores[n][c])) for c in BOTH} for n in names}
    require(len(changes) == 2 * len(comparisons) and len(paths) == 2 * len(names), "CALENDAR_COUNT")
    print("Reconciled", year, dict(totals), "controls", len(controls), flush=True)
    return (
        dict(scores=scores, totals=dict(totals), controls=sorted(controls), daily=daily, paired=base),
        paths_net,
        changes,
    )


def evaluate(check=False):
    x = build(verify=True)
    publish(HERE / "sources.json", x.coverage, check)
    refs = read(PRIOR)["accounts"]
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
        v["gate"] = evaluate_gate(v)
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
