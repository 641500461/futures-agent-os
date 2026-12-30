"""Frozen study and independent hooks for 10:00 entry decisions, all quantities in the price grid."""

from __future__ import annotations
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "regime"
sys.path.insert(0, str(PREV))

import reg_rules as previous  # noqa:E402
from reg_rules import (  # noqa:E402,F401
    BOTH,
    CASES,
    START,
    CAP,
    TIERS,
    PRODUCTS,
    DAYS,
    FIRST,
    YEARS,
    NAMES,
    CU,
    CF,
    PP,
    HOG,
    Y,
    Signal,
    Terms,
    read,
    publish,
    source,
    src,
    sign,
    require,
    throttle,
    prior,
    CONTROL,
)

PLAN = read(HERE / "strategy.json")
RUNTIME = source.ROOT / ".runtime/arch008-20261230-protection"
GROUP = (CU, CF, PP)
CU_RULES = PLAN["copper"]["arms"]
CF_RULES = PLAN["cotton"]["arms"]
PP_RULES = PLAN["pp"]["arms"]
OLD = tuple(PLAN["controls"]["maintain"])
MIRROR = tuple(PLAN["controls"]["mirror"])
COPPER = tuple(CU_RULES)
COTTON = tuple(k + suffix for k in CF_RULES for suffix in ("", "X"))
LONGS = tuple(PP_RULES)
TRIAL = (*COPPER, *COTTON, *LONGS)
SUPPLEMENT = (*COTTON, *LONGS)
ANCHOR = {CU: "C05", CF: "FL", PP: "AV"}
PRODUCT = {
    **dict.fromkeys(COPPER, CU),
    **dict.fromkeys(COTTON, CF),
    **dict.fromkeys(LONGS, PP),
    "C05": CU,
    "audit-F": CU,
    "FL": CF,
    "AV": PP,
}
OVERLAY = {k: ANCHOR[PRODUCT[k]] + "+" + k for k in SUPPLEMENT}
BENCH = (*TRIAL, *OLD, *OVERLAY.values())
PRODUCT.update({v: PRODUCT[k] for k, v in OVERLAY.items()})
RAW = {k: (k.removesuffix("X") if k in COTTON else "C05" if k in COPPER else PP_RULES[k][1]) for k in TRIAL}
FAMILY = {CU: "copper", CF: "cotton", PP: "pp"}
SPECS = {p: PLAN[key] for p, key in FAMILY.items()}
EXITS = {p: {"dist_pct": [100, 50, 75], "age": SPECS[p]["horizon"]} for p in GROUP}
require(
    PLAN["parent"] == "8606f73"
    and PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["funds"] * 100 == START
    and PLAN["budget_ppm"] == {**{p: TIERS[p] for p in GROUP}, "joint": CAP}
    and PLAN["inputs"]["seconds"] == [300, 86400]
    and list(GROUP) == PLAN["products"]
    and [SPECS[k]["atr_pct"] for k in previous.GROUP] == [100, 50, 75]
    and len(set(BENCH)) == len(BENCH) == 93
    and len(TRIAL) == 51
    and not any(PLAN[k] for k in ("promotion_eligible", "order_authority", "change_weekly")),
    "SCOPE",
)


def cotton_flags(history, am):
    """Only yesterday's same-month daily series and the completed first daytime hour."""
    require(len(history) == 61 and len(am) == 4 and history[-1][0] < am[0][0], "PREFIX")
    h = history
    prior_low = min(row[4] for row in h[-6:-1])
    low, ref = h[-1][5], am[-1][5]
    return dict(
        rise3=int(low > h[-4][5]),
        prior_fail=int(low < prior_low <= max(row[3] for row in am) and ref < prior_low),
        cross5=int(5 * low > sum(row[5] for row in h[-5:]) > 5 * ref),
        lighter=int(5 * h[-1][6] < sum(row[6] for row in h[-6:-1])),
    )


def intent(p, z, additional):
    if p == CU:
        return ["C05"] if additional["side"] else []
    choices = previous.vote(p, z)
    if p == PP:
        names = [k for k in ("PL3", "PL5") if k in choices]
        return names + (["union"] if names else [])
    require(p == CF and set(additional.values()) <= {0, 1}, "COTTON")
    down = z["trend"] < 0
    red = z["am"] < 0
    recovery = additional["rise3"]
    retest = bool(down and z["build"] > 0 and additional["prior_fail"] and red)
    swing = bool(down and recovery and red and z["vs"] < 0)
    tests = {
        "CS5": "CS5" in choices,
        "CB1": down and z["build"] > 0 and z["b5"] < 0,
        "CB2": down and z["oi"] > 0 and z["b5"] < 0,
        "CB3": retest,
        "CB4": down and z["build"] > 0 and z["oi"] > 0 and red and z["b1"] < 0,
        "CS6": "CS6" in choices,
        "CW1": swing,
        "CW2": z["d40"] < 0 and recovery and red and additional["cross5"],
        "CW3": swing and additional["lighter"],
        "CW4": down and recovery and red and z["b1"] < 0,
        "CBU": "CS5" in choices or retest,
        "CWU": "CS5" in choices or swing,
    }
    require(list(tests) == list(CF_RULES), "VERSION")
    return [k for k, val in tests.items() if val]


def requirements(p, k, z):
    if p != PP:
        return True
    _, root, gate, _ = PP_RULES[k]
    return {
        "none": True,
        "oi": z["oi"] == (1 if root == "PL3" else -1),
        "weekly": z["week"] > 0,
        "volume": z["active"] > 0,
    }[gate]


def style(k):
    if k in COPPER:
        _, trail, clock = CU_RULES[k]
        return trail + "." + clock
    if k in COTTON:
        return "failure" if k.endswith("X") else "hold"
    return PP_RULES[k][3]


def variants(p):
    return {CU: COPPER, CF: COTTON, PP: LONGS}[p]


def requested(p):
    return (
        (("lock.none", "lock.friday") + tuple(map(style, COPPER)))
        if p == CU
        else ("hold", "failure")
        if p == CF
        else ("cap", "protect", "daycap")
    )


def title(k):
    if k in COTTON:
        return CF_RULES[RAW[k]][0] + (" · 失效退出" if k.endswith("X") else "")
    return (CU_RULES if k in COPPER else PP_RULES)[k][0]
