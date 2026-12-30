"""Exploratory headroom controls kept separate from the frozen primary family."""

from __future__ import annotations
import argparse
from size_rules import HERE, SECOND, GUARD, BOTH, STARTS, CASES, require, build, read, publish, src
from size_book import operate, measure
from size_eval import CASH, FAMILY, CONTRASTS, evaluate_gate
from size_challenge import stability, execution
from protect_eval import aligned
from protect_diagnostics import fill_change
from balance_eval import sample, journey

OUTPUT = HERE / "guard-results.json.gz"
MIXED = HERE / "guard-execution.json.gz"
WINDOW = HERE / "guard-stability.json.gz"
WATCH = tuple(n for n, (g, m, p) in SECOND.items() if g in ("base", "end"))
PAIRS = [("size", g + "." + ref, n) for n, (g, m, p) in SECOND.items() for ref in ("dynamic", "reserve")]
PAIRS.extend(("extra", "base." + m, n) for n, (g, m, p) in SECOND.items() if g != "base")
STATS = GUARD["statistics"]
require(STATS["levels"] == FAMILY + 2 * len(SECOND) and STATS["contrasts"] == CONTRASTS + 2 * len(PAIRS), "PANEL_SIZE")


def evaluate(x, pace, check):
    main = read(CASH)
    accounts = {k: {} for k in SECOND}
    pairs = {}
    daily = {}
    for year in STARTS:
        labels = "metrics" if year == 2021 else "recent"
        key = "bounds" if year == 2021 else "recent_bounds"
        y = str(year)
        daily[y] = {}
        paths = {}
        for n in SECOND:
            daily[y][n] = {}
            result = accounts[n][labels] = {}
            for c in CASES:
                b = operate(x, n, c, year)
                m = result[c] = measure(b)
                if c in BOTH:
                    paths[n, c] = b
                    daily[y][n][c] = dict(net=b.net, journey=journey(b, m))
            pace.pace()
        bounds = sample({k: b.net for k, b in paths.items()}, STATS["levels"], pace)
        for (n, c), v in bounds.items():
            accounts[n].setdefault(key, {})[c] = v
        rows = pairs[y] = {}
        changes = {}
        for topic, a, b in PAIRS:
            label = a + ">" + b
            z = rows[label] = {"from": a, "to": b, "question": topic}
            for c in BOTH:
                if (a, c) not in paths:
                    original = paths[a, c] = operate(x, a, c, year)
                    require(original.net == main[y]["daily"][a][c]["net"], "SAME_CONTROL")
                left, right = paths[a, c], paths[b, c]
                diff, net = aligned(left, right)
                diff["change"] = fill_change(left, right)
                changes[label, c] = net
                z[c] = diff
        effects = sample(changes, STATS["contrasts"], pace)
        for (name, c), v in effects.items():
            rows[name][c]["bounds"] = v
        print("Headroom", y, len(accounts), len(rows), flush=True)
    for row in accounts.values():
        row["gate"] = evaluate_gate(row)
    publish(OUTPUT, dict(accounts=accounts, pairs=pairs, daily=daily), check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    opt = parser.parse_args()
    x = build()
    pace = src.Pacer()
    evaluate(x, pace, opt.check)
    stability(x, pace, opt.check, WATCH, WINDOW)
    execution(x, pace, opt.check, WATCH, MIXED)
