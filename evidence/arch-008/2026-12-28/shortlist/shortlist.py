"""Post-hoc research order for the ten ARCH-008 markets. All balances are integer fen."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from fractions import Fraction
from io import StringIO
from pathlib import Path
from statistics import mean
import sys

ROOT = Path(__file__).resolve().parent
ARCHIVE = ROOT.parent / "rotation"
PRIOR = ROOT.parents[1] / "2026-12-24" / "spread"
sys.path.insert(0, str(ARCHIVE))
from rotation_rules import (  # noqa: E402
    COMMON,
    DAYS,
    EQUAL,
    NAMES,
    PLAN as SOURCE,
    PRODUCTS,
    YEARS,
    read,
    require,
)
from rotation_eval import RESULT  # noqa: E402
from spread_account import identity  # noqa: E402

PLAN = read(ROOT / "plan.json")
FAMILIES = {k: tuple(v) for k, v in PLAN["families"].items()}
N = PLAN["take"]
BOTH = ("base", "stress")
SCENARIOS = (*BOTH, "combined", "delay")
require(
    N == 5
    and PLAN["task"] == "ARCH-008"
    and (ROOT / PLAN["source"]).resolve() == ARCHIVE
    and tuple(PLAN["products"]) == PRODUCTS
    and len(set(PRODUCTS)) == 10
    and (PLAN["from"], PLAN["through"]) == (DAYS[0], DAYS[-1])
    and tuple(k for f in FAMILIES.values() for k in f) == COMMON
    and PLAN["capital_cny"] == SOURCE["capital"] == 1_000_000
    and PLAN["limit_cny"] == EQUAL == 5000
    and len(PLAN["score"]["points"]) == 7,
    "PLAN",
)


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def csv_bytes(records):
    first, *rest = records
    buf = StringIO(newline="")
    w = csv.DictWriter(buf, first, lineterminator="\n")
    w.writeheader()
    w.writerow(first)
    for row in rest:
        require(first.keys() == row.keys(), "CSV_SCHEMA")
        w.writerow(row)
    return buf.getvalue().encode("utf-8-sig")


def yuan(fen):
    return f"{fen / 100:.2f}"


def label(markets):
    return "、".join(NAMES[p] for p in markets)


def field(m, key, year):
    # JSON object keys and in-memory yearly counters may differ in type.
    series = m[key]
    return series.get(str(year), series.get(year, 0))


def recent(m, key, years):
    return sum(field(m, key, y) for y in years[-2:])


def coverage(m, years):
    counts = [field(m, "counts", y) for y in years]
    n = len(years)
    require(n >= 2 and sum(counts) == m["trades"] and min(counts) >= 0, "SAMPLE")
    return min(
        Fraction(1),
        Fraction(sum(counts), 5 * n),
        Fraction(sum(counts[-2:]), 10),
        Fraction(sum(min(2, x) for x in counts), 2 * n),
    )


@dataclass(frozen=True)
class Mark:
    tests: tuple[bool, ...]
    fraction: Fraction
    positive_years: int

    @property
    def points(self):
        return sum(self.tests) if self.tests[0] else 0

    @property
    def value(self):
        return 100 * self.fraction * self.points / len(self.tests)


def grade(metrics, years=YEARS, mode="standard"):
    require(mode in ("standard", "unweighted", "complete", "no_overrun", "base"), "SCORE_MODE")
    require(len(years) >= 2 and tuple(years) == tuple(sorted(set(years))), "YEARS")
    accounts = [metrics["base"]] if mode == "base" else [metrics[c] for c in BOTH]
    later = metrics["delay" if mode == "base" else "combined"]
    for m in [*accounts, later]:
        require(sum(field(m, "annual", y) for y in years) == m["net"], "YEAR_TOTAL")
        require(not any(m[k] for k in ("margin_call", "incomplete", "over_cap")), "UNUSABLE_ACCOUNT")
    wins = sum(all(field(m, "annual", y) > 0 for m in accounts) for y in years)
    tests = (
        all(m["net"] > 0 for m in accounts),
        all(recent(m, "annual", years) > 0 for m in accounts),
        3 * wins >= 2 * len(years),
        all(m["ex3"] > 0 for m in accounts),
        all(m["net"] > m["dd"] for m in accounts),
        later["net"] > 0,
        all(m["breach"] == 0 for m in accounts),
    )
    size = min(coverage(m, years) for m in accounts)
    if mode == "unweighted":
        size = Fraction(1)
    if mode == "complete" and size < 1 or mode == "no_overrun" and not tests[-1]:
        size = Fraction(0)
    return Mark(tests, size, wins)


def average(values, omit=None, equal=False):
    require(not (equal and omit) and (not omit or omit in FAMILIES) and set(values) == set(COMMON), "FAMILIES")
    if equal:
        return mean(values.values())
    return mean(mean(values[k] for k in keys) for f, keys in FAMILIES.items() if f != omit)


@dataclass(frozen=True)
class Ranking:
    marks: dict
    scores: dict

    @property
    def order(self):
        return tuple(sorted(self.scores, key=lambda p: (-self.scores[p], p)))

    @property
    def take(self):
        return self.order[:N]

    def strongest(self, p):
        return min(self.marks[p], key=lambda k: (-self.marks[p][k].value, k))


def rank(grid, years=YEARS, *, mode="standard", omit=None, equal=False):
    require(set(grid) == set(PRODUCTS), "COMPLETE_UNIVERSE")
    marks = {p: {k: grade(v, years, mode) for k, v in cells.items()} for p, cells in grid.items()}
    scores = {p: average({k: m.value for k, m in cells.items()}, omit, equal) for p, cells in marks.items()}
    return Ranking(marks, scores)


def grid_from(products):
    table = {}
    for p in PRODUCTS:
        table[p] = {}
        for k in COMMON:
            account = products[p][identity(k, EQUAL)]
            require(account["key"] == k and account["tier"] == EQUAL, "ACCOUNT_KEY")
            metrics = account["metrics"]
            for scenario in SCENARIOS:
                m = metrics[scenario]
                require(
                    m["gross"] - m["fee"] - m["slip"] == m["net"] and (m["first"], m["last"]) == (DAYS[0], DAYS[-1]),
                    "ACCOUNT_TOTAL",
                )
            table[p][k] = metrics
    return table


def archived():
    return read(RESULT)["products"]
