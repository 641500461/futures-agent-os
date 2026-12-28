"""Annual policy selected on closed prior sessions only. Flat if no eligible rule."""

from __future__ import annotations

import argparse
from fractions import Fraction

from five_rules import DAYS, YEARS, PRODUCTS, IDEAS, TIERS, publish, read, require, src
from five_source import DECISIONS
from five_book import panel, operate, TRAIN_CASES, verified_history

FIELDS = ("trades", "ex1", "dd", "breach", "margin_call", "over_cap", "incomplete")


def score(cases):
    require(tuple(sorted(cases)) == tuple(sorted(TRAIN_CASES)), "TRAIN_SCENARIOS")
    if cases["base"]["trades"] < 10 or cases["base"]["recent"] < 1:
        return None
    if any(m[k] for m in cases.values() for k in ("breach", "over_cap", "margin_call", "incomplete")):
        return None
    minimum = min(m["ex1"] for m in cases.values())
    if minimum <= 0:
        return None
    return Fraction(minimum, max(100000, max(m["dd"] for m in cases.values())))


def choose(arms):
    scores = {k: score(v) for k, v in arms.items()}
    keys = sorted((k for k, v in scores.items() if v is not None), key=lambda k: (-scores[k], k))
    return dict(key=keys[0] if keys else None, eligible=len(keys), order=keys, scores={k: str(scores[k]) for k in keys})


def decide_year(year, rows):
    require(year in YEARS[2:], "EVALUATION_YEAR")
    x = panel(rows)
    require(x.days == tuple(d for d in DAYS if int(d[:4]) < year), "TRAINING_CUTOFF")
    pace = src.Pacer()
    tables = {}
    for p in PRODUCTS:
        values = tables[p] = {}
        for k in IDEAS[p]:
            arm = values[k] = {}
            for case in TRAIN_CASES:
                m = operate(x, {p: (k, TIERS[p])}, case).metric
                require(m["last"] == x.days[-1] and m["last"].startswith(str(year - 1)), "DECISION_DATE")
                arm[case] = {**{s: m[s] for s in FIELDS}, "recent": m["counts"][str(year - 1)]}
        pace.pace()
    return dict(
        year=year,
        through=x.days[-1],
        days=len(x.days),
        choices={p: choose(t) for p, t in tables.items()},
        training=tables,
    )


def frozen():
    years = {y: read(DECISIONS / f"{y}.json") for y in YEARS[2:]}
    for year, d in years.items():
        dates = [t for t in DAYS if int(t[:4]) < year]
        require((d["year"], d["through"], d["days"]) == (year, dates[-1], len(dates)), "FROZEN_YEAR")
        require(set(d["training"]) == set(d["choices"]) == set(PRODUCTS), "COMPLETE_TRAINING")
        for p, v in d["training"].items():
            require(set(v) == set(IDEAS[p]) and choose(v) == d["choices"][p], "REPRODUCE_PICK")
    return years


def run(year, check=False):
    choice = decide_year(year, verified_history(year, staged=not check))
    publish(DECISIONS / f"{year}.json", choice, check)
    print(
        year,
        "through",
        choice["through"],
        "sessions",
        choice["days"],
        "eligible markets",
        sum(q["key"] is not None for q in choice["choices"].values()),
        flush=True,
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--next", type=int, choices=YEARS[2:])
    cfg = ap.parse_args()
    for y in YEARS[2:] if cfg.check else (cfg.next,):
        run(y, cfg.check)
