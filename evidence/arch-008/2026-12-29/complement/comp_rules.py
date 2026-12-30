"""Frozen trades, plus ex ante hypotheses. No access to path results in the afternoon decision."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "quality"
sys.path.insert(0, str(PREV))

import quality_rules as prior  # noqa:E402
from quality_rules import (  # noqa:E402,F401
    DAYS,
    YEARS,
    STARTS,
    BOTH,
    FIRST,
    PRODUCTS,
    NAMES,
    CU,
    HOG,
    PP,
    CF,
    Y,
    CORE,
    TIERS,
    CAP,
    START,
    CASES,
    Signal,
    Terms,
    require,
    read,
    publish,
    src,
    old,
)
import protect_source as source  # noqa:E402

PLAN = read(HERE / "strategy.json")
RUNTIME = source.ROOT / ".runtime/arch008-20261229-complement"
SPECS = {n["id"]: n for n in PLAN["plans"]}
PAIRS = PLAN["pairs"]
TESTS = PLAN["statistics"]
PRIMARY = PLAN["primary"]
ANCHOR = PLAN["anchor"]
FOCUS = PLAN["focus"]
LATE = PLAN["late"]
EXITS = PLAN["exits"]
GROUP = tuple(PLAN["inputs"]["replay"])

require(
    PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["seed_equity_cny"] * 100 == START
    and PLAN["budget_ppm"] == {**TIERS, "joint": CAP}
    and PLAN["products"] == list(PRODUCTS)
    and PLAN["start"] == list(STARTS)
    and GROUP == (CU, CF, Y)
    and len(SPECS) == len(PLAN["plans"]) == 46
    and all(n["mode"] in prior.REGISTRY and n["exit"] in EXITS and set(n["extra"]) <= set(LATE) for n in SPECS.values())
    and len(PAIRS) == len({frozenset((a, b)) for _, a, b in PAIRS}) == 74
    and all(a in SPECS and b in SPECS and a != b for _, a, b in PAIRS)
    and set(FOCUS) <= set(SPECS)
    and TESTS["account_family"] == 2 * (570 + 138 + len(SPECS))
    and TESTS["difference_family"] == 2 * (852 + 265 + 46 + len(PAIRS))
    and not any(PLAN[k] for k in ("promotion_eligible", "order_authority", "weekly_change")),
    "FROZEN_DESIGN",
)


def sign(u):
    return int(u > 0) - int(u < 0)


def lunch(p, a, prior_day, post, facts, extra):
    """Use completed 09:00–11:30 quarters and the previous daily, weekly and relative series."""
    morning = [*a.am, *post]
    require(p in (CF, Y) and len(a.am) == 4 and len(morning) == 9 and all(r[6] for r in morning), "BAR_COUNT")
    close = morning[-1][5]
    before = prior_day[5]
    high = max(v[3] for v in morning)
    low = min(v[4] for v in morning)
    reject = int(low < prior_day[4] < close and high <= prior_day[3]) - int(
        high > prior_day[3] > close and low >= prior_day[4]
    )
    last = sign(close - morning[-1][2])
    half = sign(2 * close - high - low)
    impulse = a.ref - before
    return dict(
        week=facts["week"],
        trend=facts["move20"],
        quiet=bool(extra["nr"] or facts["narrow"]),
        residual=extra["residual"],
        reversal=reject if reject == last == half else 0,
        escape=int(close > prior_day[3]) - int(close < prior_day[4]),
        first=sign(a.ref - a.am[0][2]),
        beyond=int(close > max(v[3] for v in a.am)) - int(close < min(v[4] for v in a.am)),
        jump=sign(impulse) if abs(impulse) * 56 >= a.tr14 else 0,
        change=sign(close - before),
        last=last,
    )


def afternoon(p, z):
    require(p in (CF, Y), "LUNCH_SCOPE")
    w, prior_trend, revert, change = z["week"], z["trend"], z["reversal"], z["change"]
    if p == CF:
        sides = {
            "failed": revert,
            "break": w if z["quiet"] and z["escape"] == w == prior_trend else 0,
            "pull": w if z["beyond"] == w == prior_trend == -z["first"] else 0,
        }
    else:
        sides = {
            "revert": change if change == -z["jump"] == z["last"] else 0,
            "relative": w if change == w == z["beyond"] == z["residual"] else 0,
            "flush": revert if revert in (w, z["residual"]) else 0,
        }
    return {k: sides[name] for k, (q, name, age, text) in LATE.items() if p == q and sides[name]}


def admissible(k, risk):
    """Additional absolute ceiling. The original equity-scaled caps are still enforced in the account."""
    return k not in LATE or risk <= (250000 if LATE[k][2] else 150000)
