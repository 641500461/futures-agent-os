"""Describe equality of daily cash paths. Distinct curves are not independent experiments."""

from __future__ import annotations

import argparse
from collections import defaultdict
from itertools import combinations
from fractions import Fraction
from statistics import median

from focus_rules import HERE, PRODUCTS, YEARS, KEYS, TIERS, market, require, read, publish, src
from focus_walk import load_until, panel
from focus_eval import BOTH, RESULT, curve
from focus_tables import selected, replay, WALK
from spread_stability import file_buffer
from spread_account import identity


def overlap(a, b):
    union = a | b
    return Fraction(len(a & b), len(union)) if union else None


def family(p, g, x, pace=None):
    pairs = defaultdict(list)
    singles = defaultdict(list)
    orders = {}
    picks = selected(g)
    labels = [identity(k, t) for k in KEYS[p] for t in TIERS] + [WALK]
    require(set(labels) == set(g["accounts"]), "VARIANTS")
    for tag in labels:
        m = g["accounts"][tag]
        primary, pressure = [replay(x, picks, m, c)[0] for c in BOTH]
        a = tuple(curve(primary))
        singles[a].append(tag)
        pairs[a, tuple(curve(pressure))].append(tag)
        orders[tag] = {(primary.days[t.begin], t.side, t.months[0]) for t in primary.orders}
        require(len(orders[tag]) == m["metrics"]["base"]["trades"], "UNIQUE_DATES")
        if pace:
            pace.pace()
    shape = []
    for (daily, stress), tags in pairs.items():
        shape.append(
            dict(
                members=tags,
                count=len(tags),
                base=sum(daily),
                stress=sum(stress),
                trades=len(orders[tags[0]]),
                nonzero=any(daily) or any(stress),
                same_dates=all(orders[k] == orders[tags[0]] for k in tags),
            )
        )
    hit = [r for r in shape if r["nonzero"]]
    names = [r["members"][0] for r in hit]
    intersections = [overlap(orders[a], orders[b]) for a, b in combinations(names, 2)]
    intersections = [v for v in intersections if v is not None]
    same_rule = [overlap(orders[a], orders[b]) for a, b in combinations(names, 2) if a.split("-")[0] == b.split("-")[0]]

    def typical(values):
        items = [r for r in values if r is not None]
        return round(float(median(items)), 6) if items else None

    return dict(
        total=len(labels),
        traded=sum(bool(v) for v in orders.values()),
        distinct_base=len(singles),
        distinct_pair=len(pairs),
        active_pairs=len(hit),
        profitable_pairs=sum(min(r["base"], r["stress"]) > 0 for r in hit),
        median_overlap=typical(intersections),
        median_same_rule=typical(same_rule),
        curves=shape,
    )


def run(check=False):
    history = load_until(YEARS[-1] + 1)
    scores = read(RESULT)["products"]
    results = {}
    buffer, w = file_buffer(
        "品种 首次出现 成员数 成员 共同入场日合约和方向 首成员成交笔数 基础净额元 加压净额元 存在损益"
    )
    pace = src.Pacer()
    for p in PRODUCTS:
        info = family(p, scores[p], panel(history, p), pace)
        for r in info["curves"]:
            w.writerow(
                [
                    market.NAMES[p],
                    r["members"][0],
                    r["count"],
                    " ".join(r["members"]),
                    int(r["same_dates"]),
                    r["trades"],
                    f"{r['base'] / 100:.2f}",
                    f"{r['stress'] / 100:.2f}",
                    int(r["nonzero"]),
                ]
            )
        print(p, {k: v for k, v in info.items() if k != "curves"})
        results[p] = info
    publish(HERE / "overlap.json", results, check)
    publish(HERE / "overlap.csv", buffer.getvalue().encode("utf-8-sig"), check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
