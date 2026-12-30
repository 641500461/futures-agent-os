"""Freeze the pre-2025 shortlist before reading any subsequent standalone outcome."""

from __future__ import annotations
import argparse
from fractions import Fraction
from collections import Counter
from solo_rules import HERE, SPECS, BY_PRODUCT, GROUP, DAYS, FIRST, PLAN, require, publish, src
from solo_book import build, operate, stats, view, LAG

SEAL = HERE / "nominations.json"
CHECKS = ("discovery_sample", "winning_years", "without_best", "check_sample", "check_net", "all_delays", "risk")
require(
    PLAN["design"]["discovery"] == [2021, 2022, 2023]
    and PLAN["design"]["check"] == [2024]
    and PLAN["design"]["locked"] == [2025, 2026],
    "SPLIT",
)


def history(t, key, first, last):
    w = view(t, [key])

    def run(case):
        return operate(w, case, first, last=last, check=case in ("stress", "combined"))

    m = stats(run("stress"))
    m["delay"] = {case: sum(run(case).net) for case in LAG}
    return m


def screen(d, v):
    tests = dict(
        discovery_sample=d["trades"] >= 12,
        winning_years=d["positive_years"] >= 2,
        without_best=d["ex1"] > 0,
        check_sample=v["trades"] >= 2,
        check_net=v["net"] > 0,
        all_delays=all(d["delay"][case] + v["delay"][case] > 0 for case in LAG),
        risk=d["safe"] and v["safe"],
    )
    require(tuple(tests) == CHECKS, "TEST_COUNT")
    return [k for k, v in tests.items() if not v]


def select(t, pace=None):
    rules = {}
    shortlist = []
    failed = Counter()
    for k in SPECS:
        d = history(t, k, 2021, 2023)
        v = history(t, k, 2024, 2024)
        misses = screen(d, v)
        failed.update(misses)
        rules[k] = dict(discovery=d, check=v, failed=misses)
        if not misses:
            shortlist.append(k)
        if pace:
            pace.pace()
    return dict(
        through=DAYS[FIRST[2025] - 1],
        parts=len(t.digests),
        products=list(GROUP),
        names=sorted(shortlist),
        failure_counts={k: failed[k] for k in CHECKS},
        rules=rules,
    )


def rank(rows, year):
    """Strictly prior annual histories. Do not break ties using late realized fills."""
    picks = {}
    for p, keys in BY_PRODUCT.items():
        scores = {}
        for k in keys:
            m = rows[k]
            require(set(map(int, m["annual"])) == set(range(2021, year)), "FUTURE")
            q = min(m["ex1"], *m["delay"].values())
            if m["trades"] >= 8 and m["positive_years"] * 2 >= year - 2021 and q > 0:
                scores[k] = Fraction(q, max(m["dd"], 100))
        picks[p] = sorted(scores, key=lambda k: (-scores[k], k))
    return picks


def rotation(t, early, pace=None):
    ranking = {}
    for y in (2023, 2024, 2025, 2026):
        rows = {}
        for k in SPECS:
            if y == 2024:
                rows[k] = early["rules"][k]["discovery"]
            else:
                rows[k] = history(t, k, 2021, y - 1)
            if pace:
                pace.pace()
        ranking[y] = dict(ranking=rank(rows, y), inputs=rows)
    return ranking


def freeze(check):
    t = build(prefix=True)
    m = select(t, src.Pacer())
    publish(SEAL, m, check)
    print("Through", m["through"], "pre-screened", m["names"], "overlapping misses", m["failure_counts"])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    freeze(ap.parse_args().verify)
