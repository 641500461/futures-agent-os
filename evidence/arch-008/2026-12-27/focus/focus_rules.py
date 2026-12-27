"""Predeclared decisions. No outcome, price path or future calendar is passed into vote()."""

from __future__ import annotations

from pathlib import Path
import sys
from collections.abc import Sequence

HERE = Path(__file__).resolve().parent
PREV = HERE.parents[1] / "2026-12-24" / "spread"
sys.path.insert(0, str(PREV))
import spread_source as source  # noqa: E402
from spread_signals import DESIGN, sign, outside  # noqa: E402

require, read, publish = source.require, source.read, source.publish
DAYS, YEARS, TIERS = source.DAYS, source.YEARS, source.TIERS
src, market, prior = source.src, source.market, source.prior
WORK = source.ROOT / ".runtime" / "arch008-20261227-focus"
PLAN = read(HERE / "strategy.json")
HOG, PP, CU = PRODUCTS = ("DCE.lh", "DCE.pp", "SHFE.cu")
DESK = PLAN["markets"]
KEYS = {p: tuple(DESK[p]["prefix"] + str(j) for j in range(7)) for p in PRODUCTS}
ANCHOR = {p: (DESK[p]["anchor"], DESK[p]["tier"]) for p in PRODUCTS}
require(source.HERE == PREV and source.ROOT == HERE.parents[3], "BINDING")
require(
    PLAN["task"] == "ARCH-008" and PLAN["mode"] == "pure_script" and tuple(PLAN["inputs"]["products"]) == PRODUCTS,
    "SCOPE",
)
require(
    tuple(PLAN["tiers"]) == TIERS
    and (DAYS[0], DAYS[-1]) == (PLAN["first"], PLAN["last"])
    and PLAN["capital"] * 100 == source.START,
    "CAPITAL",
)
require(
    all(
        len(DESK[p]["rules"]) == 6 and DESIGN[DESK[p]["path"]][2] == DESK[p]["age"] and DESK[p]["anchor"] in KEYS[p]
        for p in PRODUCTS
    ),
    "HORIZONS",
)
require(sum(map(len, KEYS.values())) * len(TIERS) == PLAN["inference"]["fixed"], "TEST_COUNT")


def labels(p):
    return dict(zip(KEYS[p], DESK[p]["rules"] + [PLAN["composite"]], strict=True))


def compressed(rows: Sequence) -> bool:
    """Mean TR3 / mean of the 17 older TRs <= 0.8. Use integer price units."""
    require(len(rows) == 21, "PRIOR_TR")
    values = [max(today[3], y[5]) - min(today[4], y[5]) for y, today in zip(rows, rows[1:])]
    a, b = sum(values[-3:]), sum(values[:-3])
    return b > 0 and a * 17 * 5 <= b * 3 * 4


def curve_data(a, b):
    require(b is not None and min(len(a.closes), len(b.closes)) >= 21, "CURVE_HISTORY")
    spread = [x - y for x, y in zip(a.closes[-21:], b.closes[-21:], strict=True)]
    return dict(
        level=sign(a.ref - b.ref),
        slope5=sign(spread[-1] - spread[-6]),
        slope20=sign(spread[-1] - spread[0]),
        pos=sum(v > 0 for v in spread[-5:]),
        neg=sum(v < 0 for v in spread[-5:]),
    )


def diagnostics(p, a, b, z, history):
    """Only derived signs and compression flags survive. No delivery bars are stored."""
    data = {name: sign(z[name]) for name in ("am", "am_net", "q", "weekly", "d20", "escape", "build")}
    if p == HOG:
        c = a.closes
        data.update(
            d5=sign(c[-1] - c[-6]),
            d60=sign(c[-1] - c[-61]),
            above5=sign(a.ref * 5 - sum(c[-5:])),
            box10=outside(a.ref, c[-10:]),
            box20=outside(a.ref, c[-20:]),
            pulse=2 * abs(c[-1] - c[-6]) >= abs(c[-1] - c[-21]),
        )
    elif p == PP:
        data.update(curve_data(a, b))
    else:
        require(p == CU, "MARKET")
        data.update(nr=z["nr"], narrow=compressed(history), rank=z["bw"])
    return data


def vote(p, z):
    """Every child requires its broad control. A neutral observation has no direction."""
    if p == HOG:
        d = z["am_net"]
        if not d or z["q"] != d:
            return 0, ()
        tests = (
            z["box20"] == d,
            z["d20"] == z["weekly"] == d,
            z["d60"] == z["d20"] == z["above5"] == d and z["d5"] == -d,
            z["d20"] == -d and z["d5"] == z["box10"] == d,
            z["d20"] == z["d5"] == z["escape"] == d and z["pulse"],
        )
    elif p == PP:
        d = z["am"]
        if not d or z["d20"] != d:
            return 0, ()
        week = z["weekly"] == d
        basis = z["level"] == d and d * z["slope5"] >= 0
        tests = (
            week,
            basis,
            week and basis,
            z["level"] == d and z["pos" if d == 1 else "neg"] >= 4,
            z["slope5"] == z["slope20"] == d,
        )
    else:
        require(p == CU, "MARKET")
        d = z["am"]
        if not d or z["escape"] != d or z["q"] * d < 0:
            return 0, ()
        tests = (z["nr"], z["build"] > 0, z["nr"] and z["build"] > 0, z["narrow"], z["rank"] <= 12)
    require(d in (-1, 1) and all(type(v) is bool for v in tests), "DECISION")
    flags = (True, *tests, sum(tests) >= 3)
    return d, tuple(k for k, v in zip(KEYS[p], flags, strict=True) if v)
