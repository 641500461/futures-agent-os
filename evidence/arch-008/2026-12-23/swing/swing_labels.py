"""Plain-language labels for local research exports."""

from swing_base import HOLDS
from swing_rules import RULES

MODE = {"one": "独立一手研究", "budget": "单笔预算限制"}
HORIZONS = {"short": "短波段", "wave": "中波段", "rider": "长波段"}
SCENARIOS = {
    "base": "主情景",
    "double": "双倍滑点",
    "stress": "成本加压",
    "delay": "推迟一根",
    "combined": "延迟并加压",
    "shorter": "持有期缩短",
    "longer": "持有期延长",
    "reverse": "反向对照",
    "thin": "薄量盈利归零",
}
REASONS = {"stop": "止损或移动保护", "target": "止盈", "roll": "换月", "time": "到期", "cut": "年末或样本结束"}
EXTRA = {
    "stage": ("固定入选后跟踪", "仅用 2021 至 2023 年选一次，2024 年检查，2025 年起继续跟踪，不换规则。"),
    "own": ("本品种逐年选择", "2023 年起，每年只用本品种此前年度的账本选一条，不达标就空仓。"),
    "external": ("其他九品种选规则", "2023 年起，每年用其余九个品种此前的表现选共用规则，不达标就空仓。"),
    "consensus": ("多周期表决", "同向票数至少比反向多 3 票，同时来自至少两档持仓期。采用支持票最多的一档。"),
}
BAD = {
    "sample": "总笔数",
    "years": "盈利年数",
    "ending": "最后两年",
    "without_three": "剔除最佳三笔",
    "direction": "反向对照",
    "funded": "保证金",
    "budget": "单笔超限",
    "frequency": "分年笔数",
    "halves": "盈利半年数",
    "periods": "分段净额",
    "stress_test": "近两年加压",
    "concentration": "单年贡献",
    "blocks": "重采样下界",
    "family": "同组多重检验",
    "simultaneous": "全部多重检验",
    **SCENARIOS,
}
BAD_TRAIN = {
    "sample": "训练笔数",
    "years": "盈利年数",
    "conditions": "成本或延迟",
    "ex1": "剔除最大盈利单",
    "funded": "保证金",
    "budget": "单笔风险",
}
STATUS = {
    "cash": "选择空仓",
    "unavailable": "预热、换月或资料不足",
    "occupied": "已持仓或当日退出",
    "idle": "方向条件未满足",
    "budget": "超预算",
    "capital": "保证金不足",
    "band": "价格超区间",
    "empty": "无开盘成交",
    "trades": "完成交易",
}


def label(key):
    if not key:
        return "空仓"
    if key in RULES:
        return RULES[key][1]
    if key in EXTRA:
        return EXTRA[key][0]
    direction, h = key.split("_")
    return HORIZONS[h] + ("持续做多" if direction == "long" else "持续做空")


def explain(key):
    if key in EXTRA:
        return EXTRA[key][1]
    h, _, detail = RULES[key]
    n, s, t, g = HOLDS[h]
    return (
        detail
        + f" 最长 {n} 个交易日。止损 {s / 100:g} 倍日波幅，移动保护 {t / 100:g} 倍。"
        + (f"目标 {g / 100:g} 倍。" if g else "")
    )


def reason(q):
    if "stage" in q:
        v = q["stage"]
        if not v["key"]:
            return "训练未选出"
        if not v["validation"]:
            return "筛选期未通过"
        return "仅后续诊断为正" if v["diagnostic"] else "跟踪未达标"
    return "、".join(BAD[k] for k in q["gate"]["failed"]) or "通过历史条件"


def level(q):
    if "stage" in q:
        return "分段跟踪"
    g = q["gate"]
    if g["strong"]:
        return "通过组合校正"
    if g["family"]:
        return "仅同组校正通过"
    if g["nominal"]:
        return "仅单项下界通过"
    if g["pre"]:
        return "基础条件通过"
    return "未通过" if q["metrics"]["base"]["trades"] else "无成交"
