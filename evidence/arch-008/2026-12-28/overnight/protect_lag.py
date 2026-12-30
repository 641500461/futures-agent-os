"""Decompose execution-lag sensitivity over every ordering of five markets. Descriptive only."""

from __future__ import annotations

import argparse
from itertools import permutations
from math import factorial
from collections import Counter

from protect_rules import HERE, PRODUCTS, NAMES, read, publish, require, src
from protect_book import Panel, panel, operate, summary
from protect_cross import SCOPE, FUNDED, STARTS
from protect_dependence import members
from protect_labels import content, amount as money

PLAN = read(HERE / "lag-audit.json")
OUTPUT = HERE / "lag-results.json.gz"
SHIFTS = {"plus5": "plus5_stress", "plus10": "plus10_stress", "delay": "combined"}
CLOCK = {"plus5": "延迟5分钟", "plus10": "延迟10分钟", "delay": "下一可交易15分钟开盘"}
SIZE = len(PRODUCTS)
FULL = 2**SIZE - 1
WIDTH = factorial(SIZE)
FIELDS = ("net", "tail", "drawdown", "trades", "worst_year")
require(
    tuple(PLAN["starts"]) == STARTS and tuple(PLAN["products"]) == PRODUCTS and tuple(PLAN["windows"]) == tuple(SHIFTS),
    "LAG_PLAN",
)


def delayed(x, clock):
    """Change only attempted fill-and-exit paths. Never let the fill or lag change the signal."""
    require(clock in SHIFTS, "LAG_CASE")

    def item(menu):
        return {k: {**e, "paths": {"base": e["paths"][clock]}} for k, e in menu.items()} if menu else menu

    return Panel(x.days, {p: tuple(item(menu) for menu in x.signals[p]) for p in PRODUCTS})


def blend(a, b, bits):
    require(0 <= bits <= FULL and a.days == b.days, "FIVE_DATES")
    return Panel(a.days, {p: (b if bits & (1 << i) else a).signals[p] for i, p in enumerate(PRODUCTS)})


def increments(records):
    """Accumulate exact numerators in fen; compute the mean only for display."""
    result = {p: Counter() for p in PRODUCTS}
    require(set(records) == set(range(FULL + 1)), "ALL_SUBSETS")
    for order in permutations(range(SIZE)):
        left = 0
        for i in order:
            right = left | (1 << i)
            delta = result[PRODUCTS[i]]
            for k in FIELDS:
                delta[k] += records[right][k] - records[left][k]
            left = right
    for k in FIELDS:
        require(sum(v[k] for v in result.values()) == WIDTH * (records[FULL][k] - records[0][k]), "ATTRIBUTION_BRIDGE")
    return {p: dict(row) for p, row in result.items()}


def replay(x, h, spec, year, clock, expected, pace):
    scores = {}
    for bits in range(FULL + 1):
        b = operate(blend(x, h, bits), spec, "stress", first=year)
        m = summary(b, True)
        if bits in (0, FULL):
            original = expected["stress" if bits == 0 else SHIFTS[clock]]
            require(all(m[k] == v for k, v in original.items()), "BASE_AND_DELAY")
        scores[bits] = dict(
            net=m["net"],
            tail=m["after_both"],
            drawdown=m["dd"],
            trades=m["trades"],
            worst_year=min(m["annual"].values()),
            positive_years=sum(t > 0 for t in m["annual"].values()),
            over=m["breach"],
            pooled=m["cohort_over"],
        )
        if pace and bits % 8 == 7:
            pace.pace()
    return dict(states=[scores[i] for i in range(FULL + 1)], increments=increments(scores))


def export(report, check):
    main = []
    notes = []
    for y in STARTS:
        for n, clocks in report[str(y)].items():
            for clock, body in clocks.items():
                original = body["states"][0]
                last = body["states"][FULL]
                top = {"起始年": y, "组合": n, "加压成交时间": CLOCK[clock]}
                main.append(
                    {
                        **top,
                        "原净额元": money(original["net"]),
                        "延后净额元": money(last["net"]),
                        "变化元": money(last["net"] - original["net"]),
                        "原去集中利润元": money(original["tail"]),
                        "延后去集中利润元": money(last["tail"]),
                        "延后最差年元": money(last["worst_year"]),
                        "延后回撤元": money(last["drawdown"]),
                        "延后盈利年数": last["positive_years"],
                        "延后成交": last["trades"],
                        "延后单笔超预算": last["over"],
                        "延后组合超预算": last["pooled"],
                    }
                )
                for i, p in enumerate(PRODUCTS):
                    single = body["states"][1 << i]
                    avg = body["increments"][p]
                    notes.append(
                        {
                            **top,
                            "延后品种": NAMES[p],
                            "单独延后净额元": money(single["net"]),
                            "单独延后变化元": money(single["net"] - original["net"]),
                            "单独延后去集中利润元": money(single["tail"]),
                            "平均净变化元": money(avg["net"] / WIDTH),
                            "平均去集中利润变化元": money(avg["tail"] / WIDTH),
                            "平均回撤变化元": money(avg["drawdown"] / WIDTH),
                            "平均最差年变化元": money(avg["worst_year"] / WIDTH),
                            "平均成交变化": round(avg["trades"] / WIDTH, 3),
                        }
                    )
    publish(HERE / "lag-summary.csv", content(main), check)
    publish(HERE / "lag-effects.csv", content(notes), check)


def evaluate(check=False):
    x = panel()
    earlier = read(FUNDED)
    selected = members(earlier)
    report = {str(y): {n: {} for n in selected} for y in STARTS}
    pace = src.Pacer()
    for clock in SHIFTS:
        revised = delayed(x, clock)
        for y in STARTS:
            for n in selected:
                report[str(y)][n][clock] = replay(x, revised, SCOPE[n], y, clock, earlier[str(y)][n], pace)
        print("Execution checks", clock, len(selected) * len(STARTS) * (FULL + 1), flush=True)
    publish(OUTPUT, report, check)
    export(report, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
