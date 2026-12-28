"""Point-in-time variants over the five frozen signal families. No book or outcomes in predicates."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "five"
sys.path.insert(0, str(PREV))
import five_rules as base  # noqa: E402
from five_rules import (  # noqa: E402,F401
    CU,
    PP,
    HOG,
    CF,
    Y,
    YEARS,
    DAYS,
    PRIORITY,
    PRODUCTS,
    TIERS,
    ANCHOR,
    NAMES,
    ROOT,
    src,
    prior,
    source,
    old,
    market,
    require,
    read,
    publish,
    relative,
    augment,
    outpath,
    CASES,
)

RUNTIME = ROOT / ".runtime" / "arch008-20261228-overnight"
PLAN = read(HERE / "strategy.json")
IDEAS = PLAN["strategies"]
PAIRS = {p: [tuple(s) for s in seq] for p, seq in PLAN["comparisons"].items()}
PRIMARY = dict(zip(PRODUCTS, PLAN["primary"], strict=True))
SECONDARY = PLAN["secondary"]
BOOKS = PLAN["portfolios"]
require(
    all(
        PLAN[k] == base.PLAN[k]
        for k in ("mode", "task", "products", "tiers", "inputs", "first", "last", "anchors", "capital")
    ),
    "SCOPE",
)
require(SECONDARY == {PP: 5000} and PLAN["tests"]["scenarios"] == base.PLAN["tests"]["scenarios"], "TESTS")
require(
    sum(map(len, IDEAS.values())) == 41
    and all(
        {PRIMARY[p], ANCHOR[p], *(k for pair in PAIRS[p] for k in pair)} <= IDEAS[p].keys()
        and all(r[1] in base.IDEAS[p] for r in IDEAS[p].values())
        for p in PRODUCTS
    ),
    "COVERAGE",
)


def accept(f, side, z, extra):
    if f == "short":
        return side < 0
    if f == "long":
        return side > 0
    if f == "select_long":
        return side < 0 or z["week"] == z["move20"] == side
    if f == "strong_long":
        return side < 0 or (z["strong"] and extra["significant"])
    if f == "week":
        return z["week"] == side
    if f == "peer":
        return extra["residual"] == side
    raise ValueError("UNPLANNED_FILTER")


def decide(p, z, extra):
    proposals = base.decide(p, z, extra)
    out = {}
    for k, (_, parent, exit_rule, *filters) in IDEAS[p].items():
        a = proposals.get(parent)
        if a and all(accept(f, a.side, z, extra) for f in filters):
            out[k] = replace(a, exit=exit_rule)
    return out


def tiers(p):
    yield TIERS[p]
    if p in SECONDARY:
        yield SECONDARY[p]
