"""Research-only access to dated delivery maps, known prior features and fee assumptions."""

from __future__ import annotations
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
BASE = HERE.parents[1] / "2026-12-23"
MEDIUM = HERE.parent / "medium"
SESSION = BASE / "session-study"
SPECIAL = BASE / "specialized"
WORK = ROOT / ".runtime/arch008-20261224-spread"
sys.path[:0] = [str(SESSION), str(SPECIAL), str(MEDIUM)]
import market_scope as market  # noqa: E402

require, read, publish = market.require, market.read, market.publish
prior, src = market.prior, market.src
PRODUCTS, NAMES, DAYS = market.PRODUCTS, market.NAMES, prior.dates()[0]
YEARS = prior.YEARS
INDEX = {d: i for i, d in enumerate(DAYS)}
START = prior.START
PLAN = read(HERE / "strategy.json")
TIERS = tuple(PLAN["tiers_cny"])
require(
    ROOT == prior.ROOT and market.HERE == SPECIAL and (DAYS[0], DAYS[-1]) == (PLAN["first"], PLAN["last"]), "PROJECT"
)
require(tuple(PLAN["products"]) == PRODUCTS and START == 100 * PLAN["capital"] == 100_000_000, "SCOPE")
require(
    TIERS == (1000, 1500, 2000, 3000, 5000, 10000) and [a // 100 for a in TIERS] == PLAN["basis_points"], "RISK_TIERS"
)


def budget(tier, cash):
    require(tier in TIERS and type(cash) is int, "BUDGET")
    return max(0, min(tier * 100, tier * cash // 1_000_000, 1_000_000, cash // 100))
