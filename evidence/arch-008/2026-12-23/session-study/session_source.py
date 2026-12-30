"""Isolated bindings to the existing project research ledgers. No import of a trading service."""

from __future__ import annotations

import sys
from pathlib import Path
from functools import lru_cache

STUDY = Path(__file__).resolve().parent
PREVIOUS = STUDY.parent / "specialized"
sys.path.insert(0, str(PREVIOUS))
import market_scope as base  # noqa: E402

FIRST, LAST, ROOT, SWING = base.FIRST, base.LAST, base.ROOT, base.SWING
PRODUCTS, NAMES, ZONE = base.PRODUCTS, base.NAMES, base.ZONE
src, prior, minute, costs, grid = base.src, base.prior, base.minute, base.costs, base.grid
read, publish, require, history = base.read, base.publish, base.require, base.history

require(STUDY.parents[3] == ROOT and (prior.FIRST, prior.LAST) == ("2021-01-04", "2026-12-21"), "RESEARCH_BINDING")
STAGE = ROOT / ".runtime/arch008-20261223-session"
SPEC = read(STUDY / "strategy.json")
USE = read(STUDY / "use.json")
require(tuple(USE["products"]) == PRODUCTS and SPEC["evaluation"] == [FIRST, LAST], "SCOPE")
NAMES_BY_SLOT = ("早盘", "午休后", "尾盘")
CLOCKS = tuple(row["cut"] for row in SPEC["clock"])
LIVES = tuple(row["life"] for row in SPEC["clock"])
GOALS = tuple(row["target_r"] for row in SPEC["clock"])
CASES = prior.CASES
SIGNS = (1, -1)
PEER = {
    "DCE.pp": "SHFE.fu",
    "CZCE.CF": "DCE.pp",
    "DCE.c": "DCE.m",
    "SHFE.fu": "DCE.pp",
    "SHFE.au": "SHFE.cu",
    "SHFE.cu": "DCE.i",
    "DCE.lh": "DCE.c",
    "DCE.i": "SHFE.cu",
    "DCE.m": "DCE.y",
    "DCE.y": "DCE.m",
}
require(tuple(PEER) == PRODUCTS and len(CLOCKS) == len(LIVES) == len(GOALS) == 3, "CONTROLS")


@lru_cache(maxsize=1)
def calendar():
    return prior.dates()[0]


def stamp(t):
    from datetime import timedelta

    return (src.EPOCH + timedelta(days=t // 1440)).isoformat() + f" {(t % 1440) // 60:02d}:{t % 60:02d}"
