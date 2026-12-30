"""Predeclared two hypotheses per slot and contract family. A second product is a signal only."""

from __future__ import annotations
from types import SimpleNamespace
from session_source import PRODUCTS, require, PEER

# Names and explanations are kept with their decision functions. Positive quantities are signed
# in the direction being considered. Unsigned volume ratios and changes in open interest are shared.
DESIGNS = {
    "DCE.pp": (
        ("隔夜涨跌回吐", "夜盘向一边移动，开盘半小时反向穿过前十五分钟的量价重心，昨日效率偏低。"),
        ("燃油冲击传导", "燃料油隔夜与开盘方向相同，聚丙烯仍落后，第二刻钟已有增仓响应。"),
        ("午后偏离回归", "上午远离主成交价，午后第一根反向且回到上午的量价重心。"),
        ("换手后续行", "早盘方向在午后保持，午后同段放量，价格越过上午成交最集中的五分钟收盘。"),
        ("缩量试探失败", "午后试探上午极值未站住，尾刻量能偏低，五分钟向内。"),
        ("化工尾盘补涨跌", "燃料油全天领先，聚丙烯午后一小时跟进，上一完整周支持。"),
    ),
    "CZCE.CF": (
        ("开盘换手不前", "开盘一刻钟剧烈移动后，第二刻钟高换手却收回并越过量价重心。"),
        ("窄幅后持仓确认", "近期日波幅收缩，开市前半小时增仓并且价格脱离昨日收盘。"),
        ("旧作获利回吐", "一至八月，上午沿三日方向走，午后减仓反转且最后五分钟同向。"),
        ("秋冬重开确认", "九至十二月，重开后延续上午变化，周线与成交最密集价同向。"),
        ("尾盘回到周箱", "最后一小时曾越过已完成周的边沿，收回后尾刻再次确认。"),
        ("量价重心上移或下移", "午后相对上午加权价移动，尾盘同段放量，持仓与周方向确认。"),
    ),
    "DCE.c": (
        ("小开口回补", "低效率时小幅跳开，第二刻钟收回到昨日收盘另一侧，末五分钟没有逆转。"),
        ("饲料分歧收敛", "玉米与豆粕开盘分歧较大，玉米第二刻钟转向豆粕，同段成交充足。"),
        ("上午边沿逆转", "日线压缩，午休后触及上午边沿后折返，尾五分钟确认。"),
        ("低波时重开换手", "玉米过去五日振幅不扩张，午后量能增强，收盘超过上午重心且首小时同向。"),
        ("尾盘周均衡回归", "收盘偏离上周中点较远，日趋势效率低，最后十五分钟向周中点移动。"),
        ("预收盘增仓", "下午一小时沿上周方向走，增仓且站在当日成交重心同侧，昨日短周期无明显逆向。"),
    ),
    "SHFE.fu": (
        ("夜盘与日盘解耦", "夜盘与昨日短方向相反，开盘半小时反转且穿越第一段量价重心。"),
        ("开盘量能延续", "夜盘、开盘半小时与最新五分钟同向，第二刻钟放量且持仓未减。"),
        ("聚丙烯不跟随", "燃料油上午相对聚丙烯走得过远，午后朝差距缩小的方向运行且减仓。"),
        ("午后同向加速", "燃料油与聚丙烯上午同向，燃料油午休后沿首小时方向放量。"),
        ("尾盘减仓纠偏", "燃料油偏离当日重心，午后减仓，最后两档短周期向重心收敛。"),
        ("夜盘优势守住", "夜盘相对聚丙烯领先，午后和当日高成交价位置确认，周趋势不反向。"),
    ),
    "SHFE.au": (
        ("凌晨冲高或杀跌衰竭", "夜盘最后一个小时沿夜盘方向走，开盘半小时反向，最后五分钟确认。"),
        ("日盘缺口接力", "日盘相对凌晨收盘跳开，第二刻钟仍增仓且重心在缺口同侧。"),
        ("金铜重开错位", "黄金与沪铜上午反向，午后金价沿原方向扩张，成交量高于同段基准。"),
        ("午间重估失败", "午后第一根收回重开缺口，并转到上午量价重心另一侧。"),
        ("尾盘回测夜盘区间", "午后刺穿夜盘边沿又回到区间内，尾刻朝内。"),
        ("周线避开铜共振", "周方向与沪铜分化，黄金下午一小时与周向相同且高于对应成交重心。"),
    ),
    "SHFE.cu": (
        ("亚洲开盘修正", "沪铜和黄金夜盘方向相同，沪铜前半小时减仓反转，末五分钟延续。"),
        ("工业品重定价", "铜与铁矿石开盘同向，铜同段放量且位置越过第一段重心。"),
        ("上午拥挤解除", "上午持仓和价格一起扩张，午后首根减仓，方向反转。"),
        ("午后开口突破", "沪铜午后偏离上午收盘，首根沿缺口方向运行，铁矿石上午方向同向。"),
        ("下午成交密集区突破", "午后一小时离开上午高成交价，尾刻增仓，日线五日动量确认。"),
        ("尾盘相对回归", "铜全天相对铁矿石偏离，尾刻逆转，五分钟与重心方向相同。"),
    ),
    "DCE.lh": (
        ("无夜盘早市消化", "首刻大幅变化，次刻反向穿越首段重心，成交量未放大。"),
        ("跳开后增仓而非回补", "相对前日跳开，半小时守住缺口，最后五分钟同向增仓。"),
        ("午休后首价修正", "午后重开相对上午收盘跳开，第一刻钟收回缺口，昨日尾盘没有明显逆向。"),
        ("猪粮强弱延续", "生猪上午相对玉米领先，午后在上午重心同侧，前五日确认。"),
        ("午后反包上午", "上午单边波动后下午一小时反向吞没，尾刻同向且未明显减仓。"),
        ("收盘前减仓过度", "三日大幅移动后，午后明显减仓，尾刻朝反向且五分钟同向。"),
    ),
    "DCE.i": (
        ("增仓跳开确认", "开盘相对夜盘跳开，持仓增加，半小时仍在同侧且尾五分钟确认。"),
        ("夜盘拥挤释放", "夜盘偏离昨日收盘，第二刻钟放量减仓，价格向前收回归。"),
        ("午后冲击不延续", "同段成交显著放大，午后刺穿上午区间边沿又收回。"),
        ("黑色与铜共同突破", "上午铁矿和铜同向，午后铁矿增仓并越过上午成交重心。"),
        ("尾盘增仓效率", "午后一小时方向明确，尾刻仍增仓且价格在当日高成交价同侧。"),
        ("铁铜分歧反转", "铁矿全天相对沪铜偏离，最后一刻钟朝铜靠拢，末五分钟确认。"),
    ),
    "DCE.m": (
        ("隔夜压榨分歧延续", "豆粕夜盘相对豆油领先，早盘成交放大且与昨日尾盘重心同向。"),
        ("开盘相对饲料回归", "豆粕开盘明显落后玉米，次刻追赶并越过首段重心。"),
        ("午后油粕轮动", "上午粕弱油强或相反，午后粕反转并越过上午高成交价。"),
        ("生长季重开量价", "四至九月，午后首根放量，早盘前一小时方向一致且尾五分钟确认。"),
        ("尾盘仓差确认", "午后豆粕强于或弱于玉米，尾刻增仓同时前五日变化同向。"),
        ("隔夜偏离被修复", "日间重回前收另一侧，最后一小时和尾刻进一步逆转夜盘偏离。"),
    ),
    "DCE.y": (
        ("开盘油粕强弱切换", "豆油夜盘相对豆粕走弱或走强，日盘前半小时反向，末五分钟同向。"),
        ("燃油与油脂共振", "开盘半小时豆油和燃料油同向，豆油量价重心和持仓确认。"),
        ("上午折价修复", "上午收盘偏离均价，午后反向穿越成交最集中的五分钟价格。"),
        ("油粕午后再分化", "上午相对豆粕走强或走弱，午后第一刻钟同向增仓并保持重心。"),
        ("尾盘能源传导", "燃料油午后领先，豆油跟随，昨日末一分钟和五分钟不同时反向。"),
        ("周区间边沿失败", "最后一小时越过前周高低后回到区间，尾刻逆转且成交不低于常态。"),
    ),
}

# Each name uses exactly the eligible observations at a given checkpoint.
SIGNED = set(
    "gap restart night late first short q day move prior_v node centre loc week trend d3 d5 m1 m5 hour am am_v am_node noon reopen af af_v am_hit wk_hit ng_hit wdist old old_v".split()
)


def conditions(p, slot, a, b, x):
    # Positive = the proposed side. e.g. a.day is close minus day-session open, in daily ATR units.
    if p == "DCE.pp":
        return (
            (
                a.night < -0.12 and a.day > 0 and a.prior_v > 0 and a.eff < 0.38,
                b.night > 0.08 and b.day > 0 and b.move - a.move > 0.12 and a.q > 0 and a.flow > 0,
            ),
            (a.am_v < -0.045 and a.q > 0 and a.prior_v > 0, a.am > 0.06 and a.q > 0 and a.hot > 1.15 and a.am_node > 0),
            (a.am_hit > 0 and a.hot < 1 and a.short > 0, b.move - a.move > 0.2 and a.af > 0 and a.week > 0),
        )[slot]
    if p == "CZCE.CF":
        return (
            (
                a.first < -0.1 and a.hot > 1.1 and a.prior_v > 0 and a.q > 0,
                a.rel < 0.95 and a.load > 0 and a.move > 0.12 and a.q > 0,
            ),
            (
                a.month <= 8 and a.am < -0.07 and a.d3 < 0 and a.flow < 0 and a.q > 0 and a.short > 0,
                a.month >= 9 and a.am > 0 and a.q > 0 and a.week > 0 and a.am_node > 0,
            ),
            (a.wk_hit > 0 and a.q > 0, a.af_v > 0.08 and a.hot > 1.1 and a.flow > 0 and a.week > 0),
        )[slot]
    if p == "DCE.c":
        return (
            (
                -0.2 < a.gap < 0 and a.eff < 0.35 and a.move > 0 and a.q > 0 and a.short >= 0,
                b.first - a.first > 0.12 and b.first > 0 and a.q > 0 and a.hot > 0.8,
            ),
            (a.rel < 1 and a.am_hit > 0 and a.short > 0, a.rel <= 1 and a.hot > 1.15 and a.prior_v > 0 and a.hour > 0),
            (
                a.wdist < -0.45 and a.eff < 0.4 and a.q > 0,
                a.af > 0.03 and a.week > 0 and a.flow > 0 and a.centre > 0 and min(a.m1, a.m5) >= -0.05,
            ),
        )[slot]
    if p == "SHFE.fu":
        return (
            (
                a.night < -0.1 and a.d3 > 0 and a.day > 0 and a.prior_v > 0,
                a.night > 0.08 and a.day > 0 and a.short > 0 and a.hot > 1 and a.flow >= 0,
            ),
            (
                b.am - a.am > 0.25 and a.q > 0 and a.flow < 0,
                a.am > 0 and b.am > 0 and a.hour > 0 and a.q > 0 and a.hot > 1.1,
            ),
            (
                a.centre < -0.06 and a.af_oi < 0 and a.q > 0 and a.short > 0,
                a.night - b.night > 0.2 and a.af > 0 and a.node > 0 and a.trend >= 0,
            ),
        )[slot]
    if p == "SHFE.au":
        return (
            (
                a.late < -0.08 and a.night < 0 and a.day > 0 and a.short > 0,
                a.restart > 0.025 and a.q > 0 and a.flow > 0 and a.prior_v > 0,
            ),
            (a.am > 0 and b.am < 0 and a.q > 0 and a.hot > 1, a.reopen < -0.01 and a.noon > 0 and a.prior_v > 0),
            (a.ng_hit > 0 and a.q > 0, a.week > 0 and b.week < 0 and a.af > 0 and a.prior_v > 0),
        )[slot]
    if p == "SHFE.cu":
        return (
            (
                a.night < -0.08 and x.night < 0 and a.day > 0 and a.load < 0 and a.short > 0,
                a.day > 0.03 and b.day > 0.03 and a.hot > 1 and a.prior_v > 0,
            ),
            (a.am < -0.08 and a.am_oi > 0 and a.flow < 0 and a.q > 0, a.reopen > 0.015 and a.q > 0 and b.am > 0),
            (
                a.af > 0.07 and a.am_node > 0 and a.flow > 0 and a.d5 > 0,
                b.move - a.move > 0.3 and a.q > 0 and a.short > 0 and a.prior_v > 0,
            ),
        )[slot]
    if p == "DCE.lh":
        return (
            (
                a.first < -0.12 and a.q > 0 and a.prior_v > 0 and a.hot < 1.1,
                a.gap > 0.1 and a.move > 0 and a.short > 0 and a.flow > 0,
            ),
            (a.reopen < -0.025 and a.noon > 0 and a.old >= -0.1, a.am - b.am > 0.2 and a.prior_v > 0 and a.d5 > 0),
            (
                a.am < -0.12 and a.day > 0 and a.q > 0 and a.af_oi >= -0.01,
                a.d3 < -1 and a.af_oi < -0.005 and a.q > 0 and a.short > 0,
            ),
        )[slot]
    if p == "DCE.i":
        return (
            (
                a.restart > 0.03 and a.load > 0 and a.day > 0 and a.short > 0,
                a.night < -0.18 and a.hot > 1.1 and a.flow < 0 and a.q > 0,
            ),
            (a.hot > 1.4 and a.am_hit > 0, a.am > 0 and b.am > 0 and a.flow > 0 and a.prior_v > 0),
            (a.af > 0.12 and a.flow > 0 and a.node > 0, b.move - a.move > 0.3 and a.q > 0 and a.short > 0),
        )[slot]
    if p == "DCE.m":
        return (
            (
                a.night - b.night > 0.15 and a.hot > 1 and a.day > 0 and a.old_v > 0,
                x.first - a.first > 0.15 and a.q > 0 and a.prior_v > 0,
            ),
            (
                a.am < 0 and b.am > 0 and a.q > 0 and a.am_node > 0,
                4 <= a.month <= 9 and a.hot > 1.1 and a.hour > 0 and a.q > 0 and a.short > 0,
            ),
            (a.af - x.af > 0.08 and a.flow > 0 and a.d5 > 0, a.night < -0.12 and a.move > 0 and a.af > 0 and a.q > 0),
        )[slot]
    if p == "DCE.y":
        return (
            (
                b.night - a.night > 0.18 and a.day > 0 and a.short > 0,
                a.day > 0 and x.day > 0 and a.prior_v > 0 and a.load > 0,
            ),
            (
                a.am_v < -0.05 and a.q > 0 and a.am_node > 0,
                a.am - b.am > 0.12 and a.flow > 0 and a.q > 0 and a.prior_v > 0,
            ),
            (x.af - a.af > 0.1 and a.af > 0 and max(a.m1, a.m5) >= 0, a.wk_hit > 0 and a.q > 0 and a.hot >= 1),
        )[slot]
    raise ValueError("UNKNOWN_PRODUCT")


OTHER = {"SHFE.cu": "SHFE.au", "DCE.m": "DCE.c", "DCE.y": "SHFE.fu"}
# Missing cross-market inputs invalidate only those tests that use that market.
REFERENCES = {
    "DCE.pp": {1: 1, 5: 1},
    "CZCE.CF": {},
    "DCE.c": {1: 1},
    "SHFE.fu": {2: 1, 3: 1, 5: 1},
    "SHFE.au": {2: 1, 5: 1},
    "SHFE.cu": {0: 2, 1: 1, 3: 1, 5: 1},
    "DCE.lh": {3: 1},
    "DCE.i": {3: 1, 5: 1},
    "DCE.m": {0: 1, 1: 2, 2: 1, 4: 2},
    "DCE.y": {0: 1, 1: 2, 3: 1, 4: 2},
}
require(tuple(DESIGNS) == PRODUCTS and all(len(v) == 6 for v in DESIGNS.values()), "RULE_COUNT")


def orient(v, side):
    return SimpleNamespace(**{k: side * x if k in SIGNED else x for k, x in v.items()})


def get_votes(p, slot, group):
    if p not in group:
        return [None, None]
    first = group.get(PEER[p])
    second = group.get(OTHER.get(p))
    results = []
    for side in (1, -1):
        a = orient(group[p], side)
        b = orient(first, side) if first else a
        x = orient(second, side) if second else a
        results.append(conditions(p, slot, a, b, x))
    votes = []
    for k, (long, short) in enumerate(zip(*results, strict=True)):
        peer = REFERENCES[p].get(2 * slot + k)
        if (peer == 1 and not first) or (peer == 2 and not second):
            votes.append(None)
        else:
            require(not (long and short), "CONFLICTING_SIGNAL")
            votes.append(int(long) - int(short))
    return votes
