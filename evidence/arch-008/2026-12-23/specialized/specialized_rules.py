"""Seventy hypotheses. An evaluator can see factors at 10:00, never an order or an outcome."""

from __future__ import annotations

from typing import NamedTuple
from market_scope import PRODUCTS, require


class Study(NamedTuple):
    key: str
    title: str
    days: int
    memo: str
    peer: str = ""
    kind: str = "single"


# All thresholds operate on the particular deliverable's own volatility, not a common point move.
# Even the related-market directional studies have only one leg. Each explicit pair pays on two.
DESIGNS = {
    "DCE.pp": (
        Study("pp_box", "箱沿开盘回摆", 4, "低效率区间边沿，隔夜同向超调后早盘回收。"),
        Study("pp_cost", "燃油先动后跟随", 6, "燃油先向周趋势方向移动，聚丙烯早盘跟进且涨跌幅仍落后。", "SHFE.fu"),
        Study("pp_stack", "增仓挤出窄幅", 8, "近五日振幅收缩，开盘增仓越过前日高低。"),
        Study("pp_reopen", "夜盘缺口二次确认", 4, "夜盘方向与日线一致，日盘回踩未吞掉夜盘变化。"),
        Study("pp_fu", "聚丙烯与燃油偏离回补", 6, "五日标准化变化分化后，首小时差距缩小。", "SHFE.fu", "pair"),
    ),
    "CZCE.CF": (
        Study("cf_new", "秋季新旧作切换", 10, "九至十一月周线与二十日方向一致，首小时延续。"),
        Study("cf_spring", "春夏波幅释放", 8, "三至八月振幅收缩后，首小时放量且突破。"),
        Study("cf_fade", "长影拒绝隔夜追价", 4, "前日长影一端再遭测试，首小时收回前日区间。"),
        Study("cf_textile", "棉与化纤代理分化", 6, "棉花周线偏强或偏弱，早盘相对聚丙烯强弱继续扩大。", "DCE.pp"),
        Study("cf_pp", "棉花与聚丙烯相对趋势", 8, "月度相对优势与早盘相对表现同向且两边周动量相反。", "DCE.pp", "pair"),
    ),
    "DCE.c": (
        Study("c_reclaim", "越界后收回再确认", 6, "前日收复已完成周区间，首小时重心同向。"),
        Study("c_harvest", "秋冬开盘反转", 4, "九月至次年一月，跳开后首小时反向并收回前收。"),
        Study("c_feed", "粕强弱传导", 8, "豆粕三日先行，玉米一周未跟足且首小时转为同向。", "DCE.m"),
        Study("c_quiet", "低波平台外移", 10, "短期振幅不扩张，先前持仓增长且今早突破前日。"),
        Study("c_m", "玉米与豆粕相对回归", 6, "玉米相对豆粕十日偏离、早盘反转且末刻确认。", "DCE.m", "pair"),
    ),
    "SHFE.fu": (
        Study("fu_night", "夜盘动量续行", 4, "夜盘跃迁后首小时持续，尾段仍在同侧。"),
        Study("fu_open", "夜盘转日盘反转", 4, "夜盘涨跌过大，日盘第一小时放量回吐过半。"),
        Study("fu_flow", "隔夜增仓延伸", 8, "前五日增仓，周线与隔夜同向且日盘未回吐。"),
        Study("fu_crack", "相对化工突破", 6, "相对聚丙烯三日动量领先，突破昨日区间且持仓上升。", "DCE.pp"),
        Study("fu_pp", "燃油相对聚丙烯顺势", 6, "前周强弱差与隔夜变化差、日盘首小时变化差同向。", "DCE.pp", "pair"),
    ),
    "SHFE.au": (
        Study("au_late", "深夜后半段延续", 6, "夜盘最后一小时与周线同向，早盘守住夜盘方向。"),
        Study("au_fix", "早市重开缺口回补", 4, "日盘相对凌晨收盘跳开，首小时收复缺口。"),
        Study("au_div", "金铜异向确认", 8, "金铜周动量相反，黄金突破昨日区间且铜未同向。", "SHFE.cu"),
        Study("au_v", "夜间极值回转", 4, "夜盘越过昨日区间后收回，日盘末刻同向。"),
        Study("au_cu", "金铜异向波段", 10, "周线差距扩大、隔夜各自继续分化。", "SHFE.cu", "pair"),
    ),
    "SHFE.cu": (
        Study("cu_late", "凌晨动量与早市确认", 6, "夜盘末小时及今早首小时同向，前周支持。"),
        Study("cu_roll", "近远强弱指向单腿", 8, "月差相对十日均值扩大，主力突破前日区间。"),
        Study("cu_base", "铜铁日盘共振", 8, "铜铁首小时同向，铜上周和二十日方向确认。", "DCE.i"),
        Study("cu_squeeze", "振幅收缩后开盘突破", 4, "振幅收缩，日盘未显著跳开且首小时增仓突破。"),
        Study("cu_i", "铜与铁矿石短期分化", 6, "铜相对铁矿石三日落后或领先，日盘分化开始反转。", "DCE.i", "pair"),
    ),
    "DCE.lh": (
        Study("lh_jump", "无夜盘跳空延续", 4, "相对前收跳空，首小时同向，持仓增加。"),
        Study("lh_snap", "无夜盘跳空回补", 4, "相对前收大幅跳空后放量收回过半。"),
        Study("lh_feed", "相对饲料周期转折", 10, "相对玉米的月度动量反向，生猪早盘收复前日边界。", "DCE.c"),
        Study("lh_cycle", "中周期回撤结束", 12, "六十日与周方向一致，三日回撤后早盘扭转。"),
        Study("lh_c", "生猪和玉米相对拐点", 8, "月度相对偏离同周线反向，首小时相对变化确认。", "DCE.c", "pair"),
    ),
    "DCE.i": (
        Study("i_reject", "夜盘越界回撤", 4, "夜盘穿过前日高低后回到区间内，早盘跟随回收。"),
        Study("i_flow", "放量持仓突破", 6, "昨日成交活跃，今早继续增仓并突破前日极值。"),
        Study("i_industrial", "铁铜隔夜同步", 8, "铁矿与铜隔夜同向且铁矿前五日趋势延续。", "SHFE.cu"),
        Study("i_liquidate", "减仓冲击回补", 4, "五日减仓且前日大幅波动，早盘收回部分单日冲击。"),
        Study("i_cu", "铁矿石相对铜顺势", 8, "二十日和前周相对变化同向，首小时继续扩大。", "SHFE.cu", "pair"),
    ),
    "DCE.m": (
        Study("m_seed", "春夏开盘增仓", 8, "四至九月早盘持仓增加，突破前日且周线支持。"),
        Study("m_crush", "粕油轮动单腿", 6, "豆油五日相对领先，豆粕首小时转强，反向对称。", "DCE.y"),
        Study("m_gap", "夜盘冲高回落", 4, "夜盘变化偏离三日趋势，首小时收回夜盘的一半。"),
        Study("m_feed", "饲料同向放量", 8, "豆粕和玉米五日同向，豆粕早盘放量跟随。", "DCE.c"),
        Study("m_y", "粕油短期价差回补", 4, "五日相对变化偏离，首小时与末刻相对变化一同收回。", "DCE.y", "pair"),
    ),
    "DCE.y": (
        Study("y_impulse", "油强粕弱单腿", 8, "与豆粕前周方向相反，今早相对突破且持仓增加。", "DCE.m"),
        Study("y_stock", "下半年趋势拉回", 10, "七至十二月，二十日趋势未改、夜盘逆向、早盘转回。"),
        Study("y_gap", "缺口拒绝前日极值", 4, "夜盘移动后早盘刺穿昨日极值并收回。"),
        Study("y_energy", "油脂与燃油同步", 6, "豆油和燃油隔夜同步，豆油首小时延续，周动量支持。", "SHFE.fu"),
        Study("y_m", "豆油相对豆粕延续", 8, "前周与十日相对动量同向，早盘延续。", "DCE.m", "pair"),
    ),
}
CURVES = (
    Study(
        "curve_pull", "跨期价差回归", 6, "同品种主力减固定后月，偏离过去十日均值一倍标准差后首小时回归。", "", "curve"
    ),
    Study("curve_push", "跨期价差延伸", 8, "近远价差偏离十日均值，首小时同向且近月持仓相对增强或减弱。", "", "curve"),
)
CONTROLS = {
    "DCE.pp": Study("band", "原聚丙烯区间回摆", 4, "保留上轮完整规则。", "", "prior"),
    "DCE.c": Study("retake", "原玉米周区间收复", 12, "保留上轮完整规则。", "", "prior"),
}


def studies(p, controls=False):
    return DESIGNS[p][:4] + CURVES + DESIGNS[p][4:] + ((CONTROLS[p],) if controls and p in CONTROLS else ())


require(tuple(DESIGNS) == PRODUCTS and all(len(studies(p)) == 7 for p in PRODUCTS), "DESIGNS")


def matches(key, r, b, side, month):
    """Symmetric long/short hypotheses. b is a contemporaneous reference or an empty mapping."""

    def a(field):
        return side * r[field]

    def peer(field):
        return side * b[field]

    def diff(field):
        return a(field) - peer(field)

    am = a("am")
    q = a("q")
    night = a("night")
    ahead = a("jump")
    move = a("am_net")
    br = a("escape")
    oi = r["build"] > 0
    up = r["turn"] > 1.1
    w = a("week")
    if key == "curve_pull":
        return a("z") < -1 and a("curve_move") > 0
    if key == "curve_push":
        return a("z") > 0.75 and a("curve_move") > 0 and a("migration") > 0
    if key == "pp_box":
        return abs(r["eff"]) < 0.32 and a("channel") < -0.55 and night < 0 and am > 0.08 and q >= 0
    if key == "pp_cost":
        return peer("week") > 0 and peer("night") > 0.15 and am > 0 and diff("am_net") < 0
    if key == "pp_stack":
        return r["rel"] < 0.95 and oi and br > 0
    if key == "pp_reopen":
        return min(night - 0.16, a("d5"), move) > 0 and am < 0
    if key == "pp_fu":
        return diff("d5") < -1 and diff("am") > 0.12
    if key == "cf_new":
        return month in (9, 10, 11) and min(w, a("d20"), am) > 0
    if key == "cf_spring":
        return 3 <= month <= 8 and r["rel"] < 1 and up and br > 0
    if key == "cf_fade":
        return a("wick") > 0.2 and a("reject") > 0 and am > 0
    if key == "cf_textile":
        return w > 0 and diff("d5") > 0.8 and diff("am") > 0.10 and am > 0
    if key == "cf_pp":
        return min(diff("d20") - 1, diff("am"), w, -peer("week")) > 0
    if key == "c_reclaim":
        return a("retake") > 0 and a("place") > 0.25 and am > 0
    if key == "c_harvest":
        return month in (9, 10, 11, 12, 1) and ahead < -0.1 and move > 0
    if key == "c_feed":
        return peer("d3") > 0.65 and diff("d5") < -0.5 and am > 0.06
    if key == "c_quiet":
        return r["rel"] <= 1 and r["oi"] > 0 and br > 0
    if key == "c_m":
        return diff("d10") < -1 and diff("am") > 0.1 and q > 0
    if key == "fu_night":
        return night > 0.22 and am > 0.06 and q >= 0
    if key == "fu_open":
        return night < -0.30 and 2 * am > -night and up
    if key == "fu_flow":
        return r["oi"] > 0 and min(w, night - 0.12, am) > 0
    if key == "fu_crack":
        return diff("d3") > 0.75 and br > 0 and oi
    if key == "fu_pp":
        return min(diff("week") - 0.5, diff("night"), diff("am")) > 0
    if key == "au_late":
        return min(a("late") - 0.08, night, w, move) > 0
    if key == "au_fix":
        return a("reopen") < -0.07 and am + a("reopen") > 0
    if key == "au_div":
        return w > 0 and peer("week") < 0 and br > 0 and peer("am") <= 0
    if key == "au_v":
        return a("overnight_reject") > 0 and q > 0
    if key == "au_cu":
        return min(w, -peer("week"), diff("week") - 0.75, night, -peer("night")) > 0
    if key == "cu_late":
        return min(a("late") - 0.05, am - 0.08, w) > 0
    if key == "cu_roll":
        return a("z") > 0.5 and a("curve_move") > 0 and br > 0
    if key == "cu_base":
        return min(am, peer("am"), w, a("d20")) > 0
    if key == "cu_squeeze":
        return r["rel"] < 0.95 and abs(ahead) < 0.2 and oi and br > 0
    if key == "cu_i":
        return diff("d3") < -0.75 and diff("am") > 0.1
    if key == "lh_jump":
        return ahead > 0.12 and am > 0 and oi
    if key == "lh_snap":
        return ahead < -0.2 and 2 * am > -ahead and up
    if key == "lh_feed":
        return diff("d20") < -1 and a("reject") > 0 and am > 0
    if key == "lh_cycle":
        return min(a("d60"), w, -a("d3"), am - 0.06) > 0
    if key == "lh_c":
        return diff("d20") < -1 and diff("week") > 0 and diff("am") > 0
    if key == "i_reject":
        return a("overnight_reject") > 0 and am > 0.05
    if key == "i_flow":
        return r["vol"] > 1.1 and oi and br > 0
    if key == "i_industrial":
        return min(night - 0.10, peer("night"), a("d5")) > 0
    if key == "i_liquidate":
        return r["oi"] < 0 and r["range"] > 1.1 and a("body") < -0.45 and am > 0.08
    if key == "i_cu":
        return min(diff("d20") - 1, diff("week"), diff("am")) > 0
    if key == "m_seed":
        return 4 <= month <= 9 and oi and min(br, w) > 0
    if key == "m_crush":
        return diff("d5") < -0.8 and diff("am") > 0.15 and am > 0
    if key == "m_gap":
        return night < -0.2 and a("d3") > 0 and 2 * am > -night
    if key == "m_feed":
        return min(a("d5"), peer("d5"), am) > 0 and up
    if key == "m_y":
        return diff("d5") < -1 and diff("am") > 0 and diff("q") > 0
    if key == "y_impulse":
        return min(w, -peer("week"), diff("am") - 0.12, am) > 0 and oi
    if key == "y_stock":
        return month >= 7 and min(a("d20"), -night, am - 0.05) > 0
    if key == "y_gap":
        return night < -0.12 and a("reject") > 0 and am > 0
    if key == "y_energy":
        return min(night, peer("night"), am, w) > 0
    if key == "y_m":
        return min(diff("week"), diff("d10") - 1, diff("am")) > 0
    raise ValueError("NOT_A_RULE")


def direction(study, primary, other, month):
    if study.peer and not other:
        return None
    if (study.kind == "curve" or study.key == "cu_roll") and "z" not in primary:
        return None
    votes = [d for d in (1, -1) if matches(study.key, primary, other, d, month)]
    require(len(votes) < 2, "BOTH_SIDES")
    return votes[0] if votes else 0
