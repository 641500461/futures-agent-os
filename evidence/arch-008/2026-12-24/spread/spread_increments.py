"""Measure each cap change with aligned trading days, separately for base and stressed costs."""

from __future__ import annotations

import argparse
from collections import Counter
from spread_source import DAYS, TIERS, PRODUCTS, HERE, publish, require, read, src
from spread_signals import KEYS
from spread_collect import assemble
from spread_account import identity, calendar, operate, matched, metrics
from spread_eval import OUTPUT
from spread_statistics import synchronized, WIDTHS, WIDER

CASES = ("base", "stress")
DEST = HERE / "increments.json.gz"
FAMILY = len(PRODUCTS) * len(KEYS) * (len(TIERS) - 1) * len(CASES)
require(FAMILY == 1200 and list(TIERS) == read(HERE / "diagnostics.json")["tiers"], "BUDGET_SCOPE")


def change(a, b):
    joint = matched(a, b)
    net = tuple(y - x for x, y in zip(a.net, b.net, strict=True))
    start = {v.begin: v.priced.net for v in a.orders}
    end = {v.begin: v.priced.net for v in b.orders}
    # Match by signal date inside one fixed product-rule pair.
    diff = {k: end.get(k, 0) - start.get(k, 0) for k in end.keys() ^ start.keys()}
    years = Counter()
    for i, v in diff.items():
        years[a.days[i][:4]] += v
    require(years == Counter(joint["annual"]) and sum(net) == sum(diff.values()) == joint["delta"], "DIFFERENCE_CASH")
    annual = [v for v in years.values() if v > 0]
    best = sorted((v for v in diff.values() if v > 0), reverse=True)[:3]
    excess = sum(max(-t.priced.net - t.cap, 0) for t in b.orders) - sum(max(-t.priced.net - t.cap, 0) for t in a.orders)
    joint.update(
        positive_years=len(annual),
        ex3=sum(net) - sum(best),
        exyear=sum(net) - max(annual, default=0),
        excess_change=excess,
        complete=not (a.incomplete or b.incomplete),
    )
    return joint, net


def initial(archive, products, pace):
    output = {}
    groups = {}
    link = {}
    for p in PRODUCTS:
        scores = products[p]["scores"]
        output[p] = {}
        frame = calendar(archive, p)
        for key in KEYS:
            for case in CASES:
                base = operate(frame, case, key, TIERS[0])
                for tier in TIERS[1:]:
                    ident = identity(key, tier)
                    trial = operate(frame, case, key, tier)
                    known = scores[ident]
                    require(
                        metrics(trial) == known["metrics"][case] and matched(base, trial) == known["match"][case],
                        "TIER_REPLAY",
                    )
                    stats, net = change(base, trial)
                    output[p].setdefault(ident, {})[case] = stats
                    if stats["delta"] > 0 and stats["complete"]:
                        link[p, ident, case] = groups.setdefault(net, len(groups))
                if pace:
                    pace.pace()
    return output, {v: k for k, v in groups.items()}, link


def apply(series, link, output, pace):
    require(all(len(v) == len(DAYS) for v in series.values()), "RETURN_DATES")
    resamples = []
    for width in WIDTHS:
        src.log("paired blocks", width, "positive unique", len(series))
        resamples.append(synchronized(series, width, family=FAMILY, wider=WIDER, pace=pace))
    counts = Counter()
    for p, rows in output.items():
        for ident, cases in rows.items():
            for case, cell in cases.items():
                k = link.get((p, ident, case))
                bounds = [] if k is None else [result[k] for result in resamples]
                cell["blocks"] = bounds
                for name in ("low", "corrected", "joint"):
                    cell[name] = min((w[name] for w in bounds), default=None)
            counts["compared"] += 1
            for flag in ("delta", "ex3", "exyear", "low", "corrected", "joint"):
                counts[flag] += int(all(cell["complete"] and (cell[flag] or 0) > 0 for cell in cases.values()))
    require(2 * counts["compared"] == FAMILY, "TIER_COUNT")
    return dict(rows=output, checks=counts)


def run(check=False):
    data = assemble(True)
    products = read(OUTPUT)["products"]
    pace = src.Pacer()
    details, series, link = initial(data, products, pace)
    out = apply(series, link, details, pace)
    publish(DEST, out, check)
    print(out["checks"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
