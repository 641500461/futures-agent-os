"""User-facing labels. Numerical decisions remain exclusively in balance_rules."""

from balance_rules import BENCHMARKS, PRODUCTS, NAMES, SPECS, RULES, PP, require
from protect_labels import SEATS, describe
from protect_book import identity

NICK = {
    **NAMES,
    "four": "四品种 · 不含沪铜",
    "five": "五品种 · 含沪铜",
    "pair": "生猪与棉花",
    "auxiliary": "替换与删减对照",
}
GROUPS = ["four", "five", "pair", "auxiliary", *PRODUCTS]
FEATURED = {g: BENCHMARKS[g] for g in ("four", "five", "pair")}
FEATURED.update(dict(zip(PRODUCTS, BENCHMARKS["singles"], strict=True)))
FEATURED["auxiliary"] = "AV.HS.FL.YT.one"
EXTRA = {
    "same": "",
    "veto5": "月差为正且近五日扩大时放弃。",
    "notpositive": "只在月差非正时做空。",
    "weak5": "近五日月差不能走强。",
    "confirm5": "月差为负且近五日未走强。",
    "veto20": "月差为正且近二十日扩大时放弃。",
    "weak_both": "近五日及二十日月差均未走强。",
    "persist": "月差为负，且此前五个收盘中至少四次为负。",
    "efficient": "前二十个交易日方向效率至少为 30%。",
    "peer_only": "仅保留周初相对动量分支。",
    "breakout_only": "仅保留该规则的收缩突破分支。",
    "joint_exit": "另需浮盈覆盖加压摩擦成本、距止损空间覆盖前 60 次同月跳空绝对值第 95 百分位。不满足任一条件即从 14:45 起退出。",
    "weekly": "入场时若与已完成周线不同向，改为当日退出。",
    "friday_entry": "仅对星期五新开仓改为当日退出。",
    "room_entry": "若历史跳空缓冲超过入场前结构距离，改为当日退出。",
    "excess_reserve": "另预留跳空缓冲超过结构距离的差额，不改变止损。",
    "full_reserve": "另预留全部跳空缓冲，不改变止损。",
}
CURVE = "月差取 10:00 主力减后月，变化只用截至昨日的同一对合约收盘。无完整信息不做。"


def group(spec):
    if spec.group in ("grid", "benchmark"):
        return "four" if len(spec.rules) == 4 else "five"
    return spec.group


def title(n):
    spec = SPECS[n]
    if spec.group in PRODUCTS:
        return RULES[spec.group][n][0]
    items = " / ".join(k for p, k, t in spec.rules)
    return SEATS[n.split(".")[-1]] + " · " + items


def explanation(spec):
    if spec.group in PRODUCTS:
        p = spec.group
        _, base, mode = RULES[p][spec.name]
        terms = describe(p, identity(base, spec.tier))
        return terms + EXTRA[mode] + (CURVE if p == PP and mode != "same" else "")
    pieces = "、".join(NAMES[p] + " " + key + "（" + title(key) + "）" for p, key, tier in spec.rules)
    return (
        pieces
        + "。每品种最多一手，合计至多 "
        + str(spec.slots)
        + " 手。"
        + ("只允许相反方向同时持有。" if spec.opposite else "")
        + ("聚丙烯单笔 0.15%，其余及组合 0.50%。" if any(p == PP for p, k, v in spec.rules) else "单笔及合计 0.50%。")
        + "按确认时间、计划风险、品种代码依次排序，退出当天不复用仓位。"
    )


def meta(n):
    s = SPECS[n]
    return {"范围": NICK[group(s)], "账户": n, "规则": title(n), "计划风险上限": f"{s.tier / 10000:.2f}%"}


require(all(group(SPECS[FEATURED[g]]) == g for g in GROUPS), "GROUP_PRIMARY")
