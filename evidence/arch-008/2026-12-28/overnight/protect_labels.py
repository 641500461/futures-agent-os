"""Chinese definitions shared by CSV, JSON and the offline UI."""

from protect_rules import PP, CU, HOG, CF, Y, PRODUCTS, NAMES, IDEAS
from protect_book import SPECS
from five_labels import FAIL, FLOW, CASES, EXITED, EN, EX, ROLES, facts, content, low, amount, table  # noqa:F401

LABELS = {**NAMES, "first2": "聚丙烯与沪铜", "five": "五品种组合"}
LINES = {
    "anchor": "原规则",
    "pp": "替换聚丙烯",
    "cu": "替换沪铜",
    "both": "替换前两种",
    "focus": "本轮主方案",
    "twoway": "双向参照",
}
SEATS = {"one": "单仓", "two": "两仓", "five": "五仓", "opposite": "多空各一仓", "wide": "五仓宽预算"}
ROLES = {**ROLES, "L0": "周初顺势", "PV": "月差过滤回踩"}
FAIL = {
    **FAIL,
    "joint_funding": "账户合计风险或保证金未过",
    "other_entries": "延后或穿价复核未过",
    "restart_tail": "重启后去最佳年及其余三笔或风险未过",
    "restart_individual": "重启后单项下界未过",
    "restart_family": "重启后多项下界未过",
    "restart_strong": "重启后扩大比较未过",
}
FLOW = {**FLOW, "joint": "超合计风险", "direction": "同方向占仓"}
EXITED = {**EXITED, "guard": "隔夜条件不足", "friday": "周五离场", "target": "达到止盈价"}
CASES = {
    **CASES,
    "delay": "晚一个可交易的 15 分钟开盘",
    "combined": "晚一档并加压",
    **{
        f"{k}_{c}": n + ("并加压" if c == "stress" else "")
        for k, n in (("plus5", "晚 5 分钟"), ("plus10", "晚 10 分钟"), ("through", "止盈需穿过一跳"))
        for c in ("base", "stress")
    },
}
FILTER = {
    "short": "仅空头。",
    "long": "仅多头。",
    "week": "要求与已完成周线同向。",
    "peer": "要求与前期同组相对动量一致。",
    "strong_long": "多头还需 20 日方向效率达 30% 且相对强度绝对值达到 1。",
    "select_long": "空头照常，多头另需周线与 20 日变化均向上。",
}
ENTRY = {(HOG, "HB"): EN["L0"] + "方向须与饲料相对动量一致。", (CF, "FC"): EN["blend"], (Y, "YC"): EN["aligned"]}
RULES = {
    **EX,
    "cap15": "按 1.5R 止盈。",
    "cap25": "按 2.5R 止盈。",
    "fixed": "把止损固定在确认线不利端一跳外，至少距信号价 0.4 倍日波幅且不少于四跳。",
}
GUARD = "14:30 浮盈须覆盖预估加压摩擦成本，距当前止损还要足以覆盖前 60 次跳空绝对值第 95 百分位，否则从 14:45 起退出。"
for a in ("fixed", "local"):
    RULES[a + "_day"] = RULES[a] + EX["day"]
    RULES[a + "_shield"] = RULES[a] + EX["shield"]
    RULES[a + "_gap"] = RULES[a] + GUARD
RULES["fixed_week"] = RULES["fixed_gap"] + "周五不隔夜。"
RULES["fixed_cap"] = RULES["fixed"] + RULES["cap"]


def title(p, n):
    if p in PRODUCTS:
        return IDEAS[p][n.split("-")[0]][0]
    a, b = n.split("-")
    return LINES[a] + " · " + SEATS[b]


def budget(p, n):
    return f"{SPECS[p, n].tier / 10000:.2f}%"


def meta(p, n):
    return {"品种": LABELS[p], "代码": p, "账户": n, "规则": title(p, n), "风险上限": budget(p, n)}


def describe(p, n):
    s = SPECS[p, n]
    if p in PRODUCTS:
        _, key, rule, *filters = IDEAS[p][s.rules[0][1]]
        entry = ENTRY[p, key] if (p, key) in ENTRY else EN[key]
        return entry + "".join(FILTER[q] for q in filters) + RULES[rule]
    a = "、".join(NAMES[q] + " " + key + "（" + IDEAS[q][key][0] + "）" for q, key, _ in s.rules)
    return (
        a
        + "。每品种一手，合计至多 "
        + str(s.slots)
        + " 手。"
        + ("只允许相反方向同时持有。" if s.opposite else "")
        + "聚丙烯单笔 0.15%，其余 0.50%。"
    )


def overview():
    return {p: {**facts(p), "buffer": p == CU, "later": p == PP} for p in PRODUCTS}
