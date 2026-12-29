"""Extended descriptive checks only, isolated from the original tests and their denominator."""

import argparse
from itertools import accumulate

from quality_rules import HERE, START, YEARS, STARTS, FIRST, BOTH, FOCUS, SPECS, build, publish, read, require, src
from quality_challenge import stability, execution
from quality_reference import replay, stats

EXTRA_NAMES = tuple(read(HERE / "follow.json")["names"])
WATCH = (*FOCUS, *EXTRA_NAMES)
require(len(WATCH) == len(set(WATCH)) and set(WATCH) <= set(SPECS), "DIAGNOSTIC_SET")
FUNDING = HERE / "follow-funding.json.gz"
OUTPUT = HERE / "follow-stability.json.gz"
MIXED = HERE / "follow-execution.json.gz"


def funding(x, pace, check):
    data = read(HERE / "cash.json.gz")
    result = {}
    for year in STARTS:
        obs = data[str(year)]
        bucket = result[str(year)] = {}
        for name in EXTRA_NAMES:
            choices = {y: name for y in YEARS if y >= year}
            rows = bucket[name] = {}
            for case in BOTH:
                rows[case] = {}
                for code, scale, fee in (("base", 2, False), ("tariff", 2, True), ("x15", 3, False), ("x20", 4, False)):
                    net, tickets, bounds = replay(x, choices, case, margin=scale, tariff=fee)
                    m = rows[case][code] = {**stats(net, tickets, year, YEARS[-1]), **bounds}
                    if code == "base":
                        m["twice_vs_floor"] = min(accumulate(net, initial=START)) - 2 * bounds["peak_margin_bound"]
                        require(net[FIRST[year] :] == obs["daily"][name][case]["net"], "RECONCILE")
            pace.pace()
    publish(FUNDING, result, check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    check = parser.parse_args().check
    panel = build()
    pace = src.Pacer()
    funding(panel, pace, check)
    stability(panel, pace, check, EXTRA_NAMES, OUTPUT)
    execution(panel, pace, check, EXTRA_NAMES, MIXED)
