"""Offline bindings to the previous project research. No trading API or stateful service."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parents[1] / "2026-12-23"
sys.path.insert(0, str(PREV / "specialized"))
import market_scope as binding  # noqa: E402

prior = binding.prior
SWING, SPECIAL = binding.SWING, binding.HERE
src, read, publish, require = binding.src, binding.read, binding.publish, binding.require
PRODUCTS, NAMES, YEARS = prior.PRODUCTS, prior.NAMES, prior.YEARS
grid, costs, limit = prior.grid, prior.costs, prior.limit
START = prior.START
DAYS, LABELS = prior.dates()
INDEX = {d: i for i, d in enumerate(DAYS)}
LAST = {y: max(i for i, d in enumerate(DAYS) if d.startswith(str(y))) for y in YEARS}
RULES = read(HERE / "strategy.json")
USE = read(HERE / "use.json")
STAGE = prior.ROOT / ".runtime/arch008-20261224-medium"
STOPS = ("hour", "wide")
CASES = tuple(RULES["scenarios"])
IDEAS = tuple(RULES["rules"])
WARM = RULES["warmup"]

require(SPECIAL == PREV / "specialized" and SWING == PREV / "swing" and HERE.parents[3] == prior.ROOT, "BINDING")
require(
    tuple(RULES["products"]) == tuple(USE["products"]) == PRODUCTS
    and [DAYS[0], DAYS[-1]] == RULES["scope"] == [USE["first"], USE["last"]]
    and WARM == 126
    and len(IDEAS) == len(set(IDEAS)) == 10
    and CASES == prior.CASES + ("quarter",),
    "PLAN",
)


def start(p):
    return 5 if p == "DCE.lh" else 0


def month(p, i):
    return LABELS[p].get(DAYS[i], ("", 0))[0]


def week(d):
    return date.fromisoformat(d).isocalendar()[:2]


WEEK = tuple(i == 0 or week(DAYS[i - 1]) != week(d) for i, d in enumerate(DAYS))


def factors(p):
    body = read(SWING / "tapes" / (p + ".json.gz"))
    require([r[0] for r in body] == list(DAYS[start(p) :]), "SIGNAL_CALENDAR")
    require(all(LABELS[p][d][0] == s for d, s, *_ in body), "SIGNAL_MONTH")
    return {INDEX[d]: f for d, s, f, *_ in body if f is not None}


@lru_cache(maxsize=1)
def features():
    return {p: factors(p) for p in PRODUCTS}


def variants(i):
    return (
        ("main", "fast", "late", "late_fast", "early", "far", "early_fast", "far_fast", "coarse", "coarse_fast")
        if WEEK[i]
        else ("main", "fast")
    )


def variant(case, fast):
    key = {"delay": "late", "combined": "late", "shorter": "early", "longer": "far", "quarter": "coarse"}.get(
        case, "main"
    )
    if fast:
        return "fast" if key == "main" else key + "_fast"
    return key


def span(k):
    age = 8 if k.endswith("fast") else 32
    return age * {"early": 3, "far": 5}.get(k.split("_")[0], 4) // 4


def outpath(y, source=HERE):
    return source / "receipts" / f"{y}.json.gz"
