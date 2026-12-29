"""Paired calendars, exact unchanged-hog tests and inherited inference. All cash is in fen."""

from __future__ import annotations
import argparse
from collections import Counter

from comp_rules import (
    HERE,
    PREV,
    BOTH,
    STARTS,
    SPECS,
    PAIRS,
    CASES,
    TESTS,
    PRODUCTS,
    PP,
    LATE,
    PRIMARY,
    ANCHOR,
    read,
    publish,
    src,
    require,
)
from comp_book import build, operate, measure, book, MODES
from comp_contribution import unchanged
from quality_eval import evaluate_gate, readback
from quality_contrast import passes, ratio, robust
from balance_eval import sample, journey, TESTS as SAMPLER
from protect_eval import aligned
from protect_diagnostics import fill_change

FAMILY = TESTS["account_family"]
CONTRASTS = TESTS["difference_family"]
require(
    [SAMPLER[k] for k in ("widths", "draws", "wider")] == [TESTS[k] for k in ("widths", "draws", "wide")], "SAMPLER"
)
CASH = HERE / "cash.json.gz"
RESULT = HERE / "evaluation.json.gz"
PAIR = HERE / "differences.json.gz"
CONTROLS = {n: MODES[n] for n, v in SPECS.items() if v["exit"] == "CA" and not v["extra"]}
POOL = [n for n, v in SPECS.items() if v["scope"] == "pool"]
BASES = (PRIMARY, ANCHOR)


def additional(b):
    late = [t for t in b.orders if t.signal.k in LATE]
    require(all(t.quantity == 1 or t.signal.p == PP for t in b.orders), "SIZING")
    require(all(t.quantity == 1 and (LATE[t.signal.k][2] or t.begin == t.end) for t in late), "AFTERNOON")
    return dict(
        count=len(late),
        net=sum(t.priced.net for t in late),
        wins=sum(t.priced.net > 0 for t in late),
        swing=sum(t.end > t.begin for t in late),
        day=sum(t.begin == t.end for t in late),
        risk=sum(t.risk for t in late),
    )


def cash_panel(x, year, refs, pace):
    paths = {}
    scores = {}
    totals = Counter()
    for name in SPECS:
        current = scores[name] = {}
        for case in CASES:
            b = operate(x, name, case, year)
            m = measure(b)
            if name in CONTROLS:
                key = CONTROLS[name]
                original = refs[key]["metrics" if year == 2021 else "recent"][case]
                check = book(x.original, key, case, year)
                require(
                    check.cash == b.cash
                    and check.orders == b.orders
                    and check.net == b.net
                    and readback(m) == original,
                    "PREVIOUS_" + name,
                )
                totals["previous"] += 1
            if case in BOTH:
                paths[name, case] = b
            current[case] = dict(m, late=additional(b))
            totals.update(books=1, fills=m["trades"])
        if pace:
            pace.pace()
    ratios = {k: ratio(b.net) for k, b in paths.items()}
    daily = {n: {c: dict(net=paths[n, c].net, journey=journey(paths[n, c], scores[n][c])) for c in BOTH} for n in SPECS}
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
            diff["hog"] = unchanged(first, last)
            diff["quality"] = passes(scores[a][c], scores[b][c], ratios[a, c], ratios[b, c])
            diff["products"] = {
                p: sum(
                    s * t.priced.net for s, ledger in ((-1, first), (1, last)) for t in ledger.orders if t.signal.p == p
                )
                for p in PRODUCTS
            }
            require(sum(diff["products"].values()) == diff["delta"], "VENUE_SUM")
            base[key][c] = diff
            changes[key, c] = net
    screen = {}
    for n in POOL:
        screen[n] = {}
        for c in BOTH:
            ref = paths[n, c]
            checks = screen[n][c] = {}
            for key in BASES:
                same = unchanged(paths[key, c], ref)
                quality = passes(scores[key][c], scores[n][c], ratios[key, c], ratios[n, c])
                checks[key] = dict(hog=same, quality=quality, qualified=quality and same["retained"])
    require(len(changes) == 2 * len(PAIRS) and len(paths) == 2 * len(SPECS), "CALENDARS")
    print("Reconciled", year, dict(totals), "controls", len(CONTROLS), flush=True)
    return (
        dict(scores=scores, totals=dict(totals), controls=CONTROLS, daily=daily, paired=base, screen=screen),
        {k: b.net for k, b in paths.items()},
        changes,
    )


def summarize(funds, bounds, pairs):
    out = {}
    for n in SPECS:
        v = dict(
            metrics=funds["2021"]["scores"][n],
            recent=funds["2023"]["scores"][n],
            bounds={c: bounds[2021][n, c] for c in BOTH},
            recent_bounds={c: bounds[2023][n, c] for c in BOTH},
        )
        gate = v["gate"] = evaluate_gate(v)
        if n in POOL:
            rows = [funds[str(y)]["screen"][n][c][k] for y in STARTS for c in BOTH for k in BASES]
            gate["unchanged"] = all(r["hog"]["identical"] for r in rows)
            gate["retained"] = all(r["hog"]["retained"] for r in rows)
            gate["improved"] = all(r["qualified"] for r in rows)
            gate["delta_pass"] = all(
                a + ">" + n in pairs[str(y)] and robust(pairs[str(y)][a + ">" + n][c]["bounds"])
                for y in STARTS
                for c in BOTH
                for a in BASES
            )
            gate["alternative"] = gate["full"] and gate["improved"] and gate["delta_pass"]
        out[n] = v
    return out


def evaluate(check=False):
    x = build(verify=True)
    publish(HERE / "sources.json", x.coverage, check)
    refs = read(PREV / "evaluation.json.gz")["accounts"]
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
    out = summarize(funds, bounds, pairs)
    publish(RESULT, dict(accounts=out, family=FAMILY, contrast_family=CONTRASTS), check)
    publish(PAIR, pairs, check)
    print(
        "Cost, full gate, better than both, alternative",
        *[
            sum(v["gate"].get(q, False) for v in out.values())
            for q in ("cost_and_tail", "full", "improved", "alternative")
        ],
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
