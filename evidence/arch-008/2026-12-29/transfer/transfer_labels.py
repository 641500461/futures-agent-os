"""Reader-facing definitions. Portfolio selection uses immutable codes in transfer_rules."""

from transfer_rules import NAMES, SPECS, PRODUCTS, PRIMARY as FEATURED, HOG, LABELS, require, old
from protect_book import identity
from protect_labels import title as legacy_title, describe
from balance_labels import title as prior_title, explanation as prior_description

NICK = {
    **NAMES,
    "four": "四品种 · 不含沪铜",
    "three": "三品种 · 无生猪和沪铜",
    "hog": "四品种 · 调整生猪",
    "five": "五品种 · 加入沪铜",
    "metal": "四品种 · 铜替代生猪",
}
GROUPS = ["four", "three", "hog", "five", "metal", *PRODUCTS]
FILTER = {
    "CWY": "与已完成周线方向相同",
    "CWN": "与已完成周线方向不同或周线持平",
    "CDY": "与前 20 日涨跌同向",
    "CDN": "与前 20 日涨跌不同向或持平",
    "CEY": "前 20 日方向效率至少 30%",
    "CEN": "前 20 日方向效率低于 30%",
    "C2": "周线与 20 日涨跌都同向",
    "C1": "周线与 20 日涨跌仅一项同向",
    "C0": "周线与 20 日涨跌均未同向",
    "CGL": "跳空估计不高于中位数",
    "CGH": "跳空估计高于中位数",
    "CUp": "只做多",
    "CDn": "只做空",
}
require(set(FILTER) == set(LABELS), "STATE_NAMES")


def group(s):
    return s.group


def title(n):
    s = SPECS[n]
    if s.group not in PRODUCTS:
        return "单仓 · " + " / ".join(k for p, k, t in s.rules)
    if n in FILTER:
        return "1R 隔夜 · " + FILTER[n]
    if n == "HL":
        return "饲料确认只空 · 0.30%"
    return prior_title(n) if n in old.SPECS else legacy_title(s.group, identity(n, s.tier))


def explanation(s):
    n = s.name
    if s.group not in PRODUCTS:
        line = "、".join(NAMES[p] + " " + k + "（" + title(k) + "）" for p, k, t in s.rules)
        return (
            line
            + "。每次最多一手，同日不复用仓位，按确认时刻、风险额、代码顺序分配。组合上限 0.50%，聚丙烯 0.15%，"
            + ("生猪 0.30%，" if any(p == HOG and k == "HL" for p, k, t in s.rules) else "")
            + "其余 0.50%。"
        )
    if n == "HL":
        return prior_description(SPECS["HS"]) + "生猪单笔风险上限为 0.30%。"
    if n in FILTER:
        text = prior_description(SPECS["CA"]) + "只用 10:00 信号确认时已经可见的信息筛选。" + FILTER[n] + "。"
        if n in ("CGL", "CGH"):
            text += "跳空估计取过去 60 次同合约绝对跳空金额的第 95 百分位，与此前 60 个有效估计值的中位数比较。历史不足时跳过。仅筛选入场，不增加预留资金。"
        if n in ("CEY", "CEN"):
            text += "按前 20 日日收盘净变化的绝对值除以每日绝对变化之和计算方向效率。"
        return text
    return prior_description(s) if n in old.SPECS else describe(s.group, identity(n, s.tier))


def meta(n):
    s = SPECS[n]
    return {"范围": NICK[group(s)], "账户": n, "规则": title(n), "计划风险上限": f"{s.tier / 10000:.2f}%"}


require(all(group(SPECS[FEATURED[g]]) == g for g in GROUPS), "PRIMARY_VIEWS")
