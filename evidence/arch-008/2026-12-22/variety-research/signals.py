"""Finite, deterministic proposals. No model, market-connection, fill or account capability."""

from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import NamedTuple

from intervals import WITHIN
from sources import PRODUCTS


def sign(x):
    return int(x > 0) - int(x < 0)


@dataclass(frozen=True)
class Candidate:
    code: str
    horizon: str
    title: str
    rationale: str
    subset: tuple = ()

    @property
    def group(self):
        return {"ON": "overnight", "SW": "swing"}.get(self.horizon, "intraday")

    @property
    def key(self):
        return WITHIN[self.horizon][0] if self.horizon in WITHIN else "late"


# These are hypotheses. The pools are specified before running the comparisons.
FARM = ("DCE.lh", "CZCE.CF", "DCE.c", "DCE.m", "DCE.y")
INDUSTRIAL = ("DCE.i", "DCE.pp", "SHFE.cu", "SHFE.fu")
METAL = ("SHFE.au", "SHFE.cu")
OVERNIGHT = tuple(p for p in PRODUCTS if p != "DCE.lh")
CANDIDATES = (
    Candidate(
        "opening", "A", "开盘顺势", "首 15 分钟有方向、收在区间外侧、末段至少两根 5 分钟同向，周线没有明显反向。"
    ),
    Candidate("snap", "A", "开盘冲高回落或探底回升", "首 15 分钟偏离前收，最后 5 分钟转向，尝试回到前收附近。"),
    Candidate("gap", "AD", "日盘缺口回补", "日盘开盘相对前收有缺口，15 分钟和 5 分钟同时向前收回归。"),
    Candidate("outside", "AD", "突破昨日区间", "开盘后收在昨日高低区间外，5 分钟与 15 分钟方向一致。"),
    Candidate("resume", "AD", "周内回调再启动", "上周和近五日同向，日盘开盘逆向回落，最后 5 分钟恢复。"),
    Candidate("hour", "B", "早盘一小时延续", "首小时涨跌幅与日线方向配合，收在区间外侧且高于或低于量加权均价。"),
    Candidate("excess", "B", "早盘均价回归", "一小时明显偏离量加权均价，最后 5 分钟转向且未发生强周线突破。"),
    Candidate("pm", "P", "午后接力", "上午与午后首段同向，午后末段确认，日线提供同向背景。"),
    Candidate("lunch", "P", "午后反转", "上午相对前收已显著走远，午后首段朝反方向回到均价。"),
    Candidate("nocturnal", "N", "夜盘初段回落", "夜盘开出缺口后朝前收修复，仅持有至夜盘后段。", OVERNIGHT),
    Candidate(
        "night_trend", "ND", "夜盘延续至日盘", "夜盘首段突破并与近一周方向同向，持有至本交易日收盘前。", OVERNIGHT
    ),
    Candidate(
        "night_revert", "ND", "夜盘过度反应", "夜盘偏离前收后出现短周期反转，测试回归能否延续至日盘。", OVERNIGHT
    ),
    Candidate("hog_open", "B", "生猪早盘反转", "仅日盘品种，首小时与前一天实体反向，等待短周期确认。", ("DCE.lh",)),
    Candidate("harvest", "A", "农产品低波动区间反转", "近五天幅度收缩，首 15 分钟触及前日区间一端后短周期回撤。", FARM),
    Candidate("flow", "AD", "工业品增仓突破", "近五日持仓量增加，日盘首段突破昨日价格区间并放量。", INDUSTRIAL),
    Candidate("metal_open", "AD", "金属日盘二次确认", "夜盘初始方向、前收以来变化与日盘首段一致。", METAL),
    Candidate("on_drive", "ON", "尾盘强势隔夜", "下午持续同向，最近 15 分钟确认，从尾盘持有至次日早盘。"),
    Candidate("on_revert", "ON", "尾盘反转隔夜", "日内偏离较大，尾盘向均价回归，持有至次日早盘。"),
    Candidate("on_week", "ON", "周线与尾盘共振", "上周实体、近五天与下午走势同向，避免短线逆转。"),
    Candidate("on_escape", "ON", "尾盘突破隔夜", "尾盘处在昨日区间外，最近 5 分钟没有反转，近五日方向确认。"),
    Candidate("on_fade", "ON", "日内超涨超跌隔夜回归", "相对前收日内大幅偏离，周线没有同样强的趋势，末段不再加速。"),
    Candidate("on_pullback", "ON", "顺势回撤隔夜", "二十日趋势和上周一致，日内回撤后最后 5 分钟顺势。"),
    Candidate("on_long", "ON", "多头趋势隔夜", "周线或近五日向上且二十日趋势为正，只做多。"),
    Candidate("on_short", "ON", "空头趋势隔夜", "周线或近五日向下且二十日趋势为负，只做空。"),
    Candidate("trend", "SW", "日周趋势跟随", "二十日趋势和上周或近五日一致，尾盘避免逆向冲击，方向消失即退。"),
    Candidate("slow", "SW", "中期趋势跟随", "六十日变化与二十日均线偏离同向，前周没有显著反转。"),
    Candidate("stack", "SW", "多周期方向表决", "五日、二十日、六十日、上周和下午方向中至少四项同向。"),
    Candidate("channel", "SW", "二十日通道延续", "昨日位于二十日区间外侧，五日方向确认，尾盘未明显转向。"),
    Candidate("pull", "SW", "顺大势逆短线", "二十日趋势明显，三日反向回撤，尾盘重新顺势。"),
    Candidate("stretch", "SW", "区间极端回归", "价格相对二十日均线偏离，两侧极值与短周期转向共同确认。"),
    Candidate("quiet", "SW", "低波动趋势", "短期波动低于中期水平，上周和二十日趋势同向。"),
    Candidate("open_interest", "SW", "量仓趋势", "持仓量比五天前增加，近五日方向与均线偏离同向。"),
    Candidate("long_regime", "SW", "上行阶段持多", "二十日趋势和昨日相对均线位置均为正，上周未显著转弱。"),
    Candidate("short_regime", "SW", "下行阶段持空", "二十日趋势和昨日相对均线位置均为负，上周未显著转强。"),
    Candidate("relative", "SW", "相对强弱延续", "与同期品种的标准化二十日变化中位数拉开距离，周线或近五日同向。"),
    Candidate("farm_rebound", "SW", "农产品周内回摆", "上周与三日变化相反，短时止跌或止涨后沿上周方向参与。", FARM),
    Candidate(
        "inventory", "SW", "工业品趋势确认", "近五日量仓关系支持趋势，日周方向一致且当日没有逆向突破。", INDUSTRIAL
    ),
    Candidate(
        "metal_defensive", "SW", "金属回撤后持多", "中期上行，近五日回撤尚未破坏二十日方向，下午出现企稳。", METAL
    ),
)
BOOK = {c.code: c for c in CANDIDATES}


def choices(p):
    return [c for c in CANDIDATES if not c.subset or p in c.subset]


class Snapshot(NamedTuple):
    higher: dict
    bars: dict
    relative: float | None


def snapshots(rows):
    """Compute the cross-sectional median from the same or earlier information only."""
    universe = {}
    for panel in rows.values():
        for d, r in panel.items():
            if "higher" in r:
                universe.setdefault(d, []).append(r["higher"]["d20"])
    med = {d: median(ar) for d, ar in universe.items() if len(ar) >= 6}
    return {
        p: {
            d: Snapshot(
                r.get("higher", {}), r["x"], None if d not in med or "higher" not in r else r["higher"]["d20"] - med[d]
            )
            for d, r in panel.items()
        }
        for p, panel in rows.items()
    }


def propose(candidate, snapshot):
    x = snapshot.bars.get(candidate.key)
    if not x or not snapshot.higher:
        return 0
    a = snapshot.higher
    if abs(x["m1"]) > 0.25 or abs(x["m15"]) > 0.90:
        return 0
    # Even a new rule cannot see a later checkpoint through this callback.
    keys = ("night", "open", "hour", "pm", "late")
    allowed = keys[: keys.index(candidate.key) + 1]
    closed = snapshot._replace(bars={k: snapshot.bars[k] for k in allowed if k in snapshot.bars})
    s = int(rule(candidate.code, a, x, closed))
    # A short-term shock against a longer proposal always vetoes it.
    if x["m15"] * s < -0.25 and x["m5"] * s < 0 and x["m1"] * s < 0:
        return 0
    return s


def rule(code, a, x, snapshot):
    w, d3, d5, d20, mid = a["week"], a["d3"], a["d5"], a["d20"], a["mid"]
    day = a["d1"]
    trend = sign(d20)
    week = sign(w)
    slow = sign(a.get("d60", 0))
    m1, m5, m15 = x["m1"], x["m5"], x["m15"]
    gap, run, now = x["gap"], x["run"], x["since"]
    drive = sign(m15)
    move = sign(run)
    change = sign(now)
    edge = int(x["upper"] > 0) - int(x["lower"] < 0)
    confirming = x["up5"] if drive > 0 else x["down5"]
    if code == "opening":
        return (
            drive if abs(m15) >= 0.18 and drive * x["close15"] >= 0.45 and confirming >= 2 and drive * w > -0.8 else 0
        )
    if code == "snap":
        return -change if abs(now) >= 0.28 and change * m5 < 0 and change * m1 <= 0 and change * w < 1 else 0
    if code in ("gap", "nocturnal"):
        return (
            -sign(gap)
            if abs(gap) >= 0.20 and gap * m15 < 0 and gap * m5 <= 0 and gap * now > 0 and sign(gap) * w < 1.2
            else 0
        )
    if code == "outside":
        return edge if edge * m15 > 0 and edge * m5 >= 0 and edge * day >= 0 and edge * w > -0.6 else 0
    if code == "resume":
        return week if week * d5 > 0 and week * gap < -0.06 and week * m5 > 0 and week * m1 >= 0 else 0
    if code == "hour":
        return (
            move
            if abs(run) >= 0.22
            and move * x["location"] > 0.50
            and move * x["vw"] > 0
            and move * d5 > 0
            and move * m5 >= 0
            else 0
        )
    if code == "excess":
        return -move if move * x["vw"] >= 0.11 and move * m5 < 0 and move * w < 1.2 else 0
    if code in ("pm", "lunch"):
        am = snapshot.bars.get("hour")
        if not am:
            return 0
        if code == "pm":
            return drive if drive * am["run"] > 0 and drive * m5 >= 0 and drive * d5 > 0 and drive * w >= 0 else 0
        return drive if drive * am["since"] < -0.30 and drive * m5 > 0 and drive * now < 0 and drive * w > -0.8 else 0
    if code == "night_trend":
        return drive if drive * now > 0.15 and drive * m5 >= 0 and drive * d5 > 0 and drive * w > 0 else 0
    if code == "night_revert":
        return -change if abs(now) > 0.30 and change * m5 < 0 and change * w < 0.7 else 0
    if code == "hog_open":
        return move if move * run > 0.20 and move * a["body"] < 0 and move * m5 > 0 and move * w >= 0 else 0
    if code == "harvest":
        return -edge if a["rel"] < 1 and edge * m5 < 0 and edge * w < 1 else 0
    if code == "flow":
        return edge if a["oi"] > 0 and x["accel"] >= 1 and edge * m5 > 0 and edge * w >= 0 else 0
    if code == "metal_open":
        n = snapshot.bars.get("night")
        return drive if n and drive * n["since"] > 0 and drive * now > 0 and drive * m5 >= 0 and drive * w >= 0 else 0
    if code == "on_drive":
        return (
            move
            if move * x["location"] > 0.5 and move * m15 > 0 and move * m5 >= 0 and move * now > 0 and move * w > -0.7
            else 0
        )
    if code == "on_revert":
        return -change if abs(now) > 0.35 and change * m15 < 0 and change * m5 <= 0 and change * w < 1 else 0
    if code == "on_week":
        return week if week * d5 > 0 and week * run > 0 and week * m5 >= 0 else 0
    if code == "on_escape":
        return edge if edge * d5 > 0 and edge * m5 >= 0 and edge * w >= 0 else 0
    if code == "on_fade":
        return -change if abs(now) > 0.65 and abs(w) < 1.2 and change * m15 < 0.04 and change * m5 <= 0 else 0
    if code == "on_pullback":
        return trend if trend * w > 0 and trend * now < -0.1 and trend * m5 > 0 else 0
    if code == "on_long":
        return int(d20 > 0 and max(w, d5) > 0 and m15 > -0.15 and m5 > -0.08)
    if code == "on_short":
        return -int(d20 < 0 and min(w, d5) < 0 and m15 < 0.15 and m5 < 0.08)
    if code == "trend":
        return trend if abs(d20) > 0.5 and max(w * trend, d5 * trend) > 0 and trend * m5 > -0.1 else 0
    if code == "slow":
        return slow if slow * mid > 0 and slow * w > -0.8 and slow * m15 > -0.15 and slow * m5 > -0.08 else 0
    if code == "stack":
        votes = [sign(d5), trend, slow, week, move]
        return int(votes.count(1) >= 4) - int(votes.count(-1) >= 4)
    if code == "channel":
        direction = sign(a["channel"])
        return (
            direction
            if abs(a["channel"]) > 0.6 and direction * d5 > 0 and direction * m15 > -0.15 and direction * w > -0.8
            else 0
        )
    if code == "pull":
        return trend if abs(d20) > 1 and trend * d3 < 0 and trend * m5 > 0 and trend * w > 0 else 0
    if code == "stretch":
        return -sign(mid) if abs(mid) > 1 and abs(a["channel"]) > 0.65 and mid * m5 < 0 and sign(mid) * w < 1.2 else 0
    if code == "quiet":
        return trend if a["rel"] < 1 and trend * w > 0 and trend * m5 > -0.06 else 0
    if code == "open_interest":
        return sign(d5) if a["oi"] > 0.02 and d5 * mid > 0 and sign(d5) * w > -0.5 and sign(d5) * m5 >= 0 else 0
    if code == "long_regime":
        return int(d20 > 0 and mid > 0 and w > -0.6 and m15 > -0.15 and m5 > -0.1)
    if code == "short_regime":
        return -int(d20 < 0 and mid < 0 and w < 0.6 and m15 < 0.15 and m5 < 0.1)
    if code == "relative":
        r = snapshot.relative
        return sign(r) if r is not None and abs(r) > 1.5 and max(r * w, r * d5) > 0 and sign(r) * m5 > -0.08 else 0
    if code == "farm_rebound":
        return week if week * d3 < 0 and week * m5 >= 0 and week * m15 >= 0 else 0
    if code == "inventory":
        return week if week * d5 > 0 and a["oi"] > 0 and a["vol"] >= 0.8 and week * now >= 0 and week * m5 >= 0 else 0
    if code == "metal_defensive":
        return int(slow > 0 and d20 > 0 and d5 < 0 and w > -0.8 and m5 >= 0 and run >= 0)
    raise ValueError("UNKNOWN_RULE")
