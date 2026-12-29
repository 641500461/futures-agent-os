"""Frozen single-seat quantity and second-seat tests on the original five K-line signal tapes."""

from __future__ import annotations

import sys
from pathlib import Path
from dataclasses import dataclass

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "sizing"
sys.path.insert(0, str(PREV))

import size_rules as original  # noqa:E402
from size_rules import (  # noqa:E402,F401
    BOTH,
    START,
    STARTS,
    FIRST,
    TIERS,
    CAP,
    DAYS,
    YEARS,
    PRODUCTS,
    NAMES,
    PP,
    CF,
    Y,
    HOG,
    CU,
    CASES,
    CORE,
    Signal,
    require,
    ss,
    src,
    publish,
    read,
    old,
)

PLAN = read(HERE / "strategy.json")
GROUPS = PLAN["groups"]
MODES = PLAN["modes"]
SPECS = {n: (g, m, p) for n, g, m, p in PLAN["plans"]}
PAIRS = PLAN["pairs"]
EXTRA = PLAN["diagnostics"]
FOCUS = tuple(EXTRA["names"])
TESTS = PLAN["statistics"]
REFERENCE = PLAN["reference"]
PRIMARY = PLAN["primary"]
CROSS = ("old4.one", REFERENCE, "base.one", *(p + ".one" for p in PRODUCTS))
UNIVERSE = sorted(
    n for n, (g, m, p) in SPECS.items() if p == "pool" and GROUPS[g]["slots"] == 1 and GROUPS[g]["scope"] == "old5.one"
)
require(
    PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["seed_equity_cny"] * 100 == START
    and PLAN["budget_ppm"] == {**TIERS, "joint": CAP}
    and PLAN["products"] == list(PRODUCTS)
    and PLAN["start"] == list(STARTS)
    and len(SPECS) == len(PLAN["plans"]) == 125
    and len(PAIRS) == len({frozenset((a, b)) for k, a, b in PAIRS}) == 265
    and all(a in SPECS and b in SPECS and a != b for k, a, b in PAIRS)
    and set(FOCUS) <= set(SPECS)
    and PRIMARY in UNIVERSE
    and REFERENCE in UNIVERSE
    and TESTS["account_family"] == 2 * (570 + len(SPECS))
    and TESTS["difference_family"] == 2 * (852 + len(PAIRS))
    and not PLAN["promotion_eligible"],
    "DESIGN",
)


ACCESS = read(HERE / "access.json")
ADDITIONS = {n: (g, m, "pool") for n, g, m in ACCESS["plans"]}
REGISTRY = {**SPECS, **ADDITIONS}
POLICIES = {
    **GROUPS,
    **{g: dict(scope="old5.one", add=[PP], slots=1 if g == "solo" else 2, secondary=g) for g in ACCESS["groups"]},
}
require(len(REGISTRY) == len(SPECS) + 13 and len(POLICIES) == len(GROUPS) + 4, "EXTRA_POLICIES")


@dataclass(frozen=True, slots=True)
class Terms:
    """This object has no access to realized paths, stop times, price extrema or future votes."""

    friction: int
    distance: int
    gap: int
    week: int
    move20: int
    direction: int


def scope(name):
    g, _, p = REGISTRY[name]
    return POLICIES[g]["scope"] if p == "pool" else p + ".base.one"


def build(verify=False):
    x = original.build(verify=verify)
    raw = old.history()
    x.terms = {}
    coverage = {}
    for p in PRODUCTS:
        counts = 0
        for i, events in x.agenda(p + ".base.one").items():
            (s,) = events
            row = raw[i]
            e = x.archive.signals[p][i][s.k]
            z = row["markets"][p]["facts"]
            require(
                row["day"] == DAYS[i]
                and s.k == CORE[p]
                and s.role == "core"
                and s.risk == e["distance"] + e["entry_band"] + e["friction"]
                and s.side == e["side"]
                and s.key not in x.terms
                and z["week"] in (-1, 0, 1)
                and z["move20"] in (-1, 0, 1),
                "TERMS",
            )
            x.terms[s.key] = Terms(e["friction"], e["distance"], e["gap95"], z["week"], z["move20"], s.side)
            counts += 1
        coverage[p] = {"rule": CORE[p], "signals": counts, "days": len(DAYS) - int(p == HOG) * 5}
    require(set(x.terms) == {s.key for events in x.agenda(REFERENCE).values() for s in events}, "ALIGNED_CORE")
    x.coverage = coverage
    return x
