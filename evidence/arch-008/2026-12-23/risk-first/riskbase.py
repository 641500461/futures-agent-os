"""Shared study constants. Reads only the project's pinned, local bar-study rules."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parents[1] / "2026-12-22/variety-research"
sys.path.insert(0, str(PREV))
import sources as src  # noqa: E402
import intervals as old  # noqa: E402

assert Path(src.__file__).resolve().parent == Path(old.__file__).resolve().parent == PREV
require = src.require
# In cents. Project default account and owner's absolute limits. See METHOD.md.
START = 100_000_000
MARGIN_LIMIT = 100_000_000
LOSS_LIMIT = 100_000
DAY_LIMIT = 1_000_000
SINGLE_DIV = 1_000
DAY_DIV = 100
SNAPSHOT_CAP = 99_866
DELAYS = (3, 5)
SCALES = (80, 100, 120)
PRIORITY = ("DCE.pp", "CZCE.CF", "DCE.c", "SHFE.fu")
OTHERS = ("SHFE.au", "SHFE.cu", "DCE.lh", "DCE.i", "DCE.m", "DCE.y")
NAMES = dict(
    zip(
        PRIORITY + OTHERS,
        ("聚丙烯", "棉花", "玉米", "燃料油", "黄金", "沪铜", "生猪", "铁矿石", "豆粕", "豆油"),
        strict=True,
    )
)
require(set(NAMES) == set(src.PRODUCTS), "BAD_SCOPE")
# First trade opportunity chronologically, max one opening per product/date.
# Prior-evening 22:00, 09:15, 10:00 and 13:45 Shanghai time.
POOLS = {
    "DCE.pp": ("gap", "fade", "resume"),
    "CZCE.CF": ("drive", "relative", "resume"),
    "DCE.c": ("gap", "fade", "lunch"),
    "SHFE.fu": ("night", "gap", "resume"),
    "SHFE.au": ("night", "drive", "pull"),
    "SHFE.cu": ("drive", "coil", "resume"),
    "DCE.lh": ("snap", "fade", "lunch"),
    "DCE.i": ("gap", "coil", "pull"),
    "DCE.m": ("snap", "coil", "lunch"),
    "DCE.y": ("gap", "relative", "pull"),
}
SLOTS = {
    "night": "22:00",
    "gap": "09:15",
    "drive": "09:15",
    "snap": "09:15",
    "relative": "10:00",
    "coil": "10:00",
    "fade": "10:00",
    "lunch": "13:45",
    "resume": "13:45",
    "pull": "13:45",
}
LABELS = {
    "night": "夜盘一小时延续",
    "gap": "开盘缺口回补",
    "drive": "早盘顺势",
    "snap": "开盘反转",
    "relative": "相对强弱确认",
    "coil": "收缩后突破",
    "fade": "首小时反转",
    "lunch": "午后回归",
    "resume": "午后接力",
    "pull": "午后回调恢复",
}
for seq in POOLS.values():
    order = [("22:00", "09:15", "10:00", "13:45").index(SLOTS[k]) for k in seq]
    require(sorted(set(order)) == order and len(order) == 3, "SLOT_CONFLICT")


def read(path):
    return json.loads(Path(path).read_bytes())


def terms(p):
    cfg = src.COSTS[p.upper()]["parameters"]

    def bp(key):
        a = Decimal(cfg[key]) * 10000
        require(a == int(a) and 0 < a <= 10000, "MARGIN_RATE")
        return int(a)

    fee = old.economics(p)
    require(fee.cap == SNAPSHOT_CAP, "BUDGET_REFERENCE")
    return fee.mult, bp("margin_long_rate"), bp("margin_short_rate"), fee.start, fee.today, fee.old


def fee_mult(p):
    return 4 if p == "DCE.i" else 2


def day_min(day):
    return src.minute_id(date.fromisoformat(day))
