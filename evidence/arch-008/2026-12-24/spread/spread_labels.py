"""Common presentation names. Financial amounts remain integer fen until displayed."""

from __future__ import annotations
from spread_source import require
from spread_signals import DESIGN, CASES

CASELABEL = {
    "base": "基础成本",
    "double": "每边两跳",
    "stress": "费用滑点加压",
    "delay": "延后15分钟",
    "combined": "延后并加压",
    "shorter": "持有期缩短25%",
    "longer": "持有期延长25%",
    "reverse": "反向对照",
    "thin": "薄量盈利归零",
    "quarter": "15分钟撮合",
    "legging": "第二腿不利成交",
}
EXIT = {"stop": "单腿止损", "spread": "价差止损", "roll": "换月退出", "time": "持有到期", "cut": "年度或样本结束"}
FAIL = {
    "sample": "笔数不足",
    "years": "盈利年数不足",
    "ending": "最近两年未逐年盈利",
    "without_three": "去掉前三笔盈利后不赚钱",
    "direction": "未胜过反向",
    "funded": "保证金不足",
    "budget": "存在亏损超预算或超额放行",
    "frequency": "年度或近期笔数不足",
    "halves": "盈利半年数不足",
    "periods": "分阶段收益不稳",
    "stress_test": "近期加压不盈利",
    "concentration": "单年贡献过高或总额非正",
    **{k: v + "净额非正" for k, v in CASELABEL.items()},
    "stress_ex3": "加压去前三笔后不盈利",
    "quarter_risk": "15分钟风险检查未过",
    "missing": "存在未定价持仓",
    "legging_risk": "第二腿不利成交时超限",
    "individual": "单项下界未通过",
    "family": "多重比较未通过",
    "strong": "扩大比较范围未通过",
}
TITLE = {**{k: r[0] for k, r in DESIGN.items()}, "walk": "按年滚动选择"}
LEVELS = {
    "economic": "经济条件",
    "executable": "再考虑第二腿",
    "individual": "单项统计",
    "family": "730项校正",
    "strong": "扩大至2000项",
}
require(tuple(CASELABEL) == CASES, "SCENARIO_NAMES")


def amount(fen):
    return "" if fen is None else f"{fen / 100:.2f}"


def percent(tier):
    return "滚动" if tier is None else f"{tier / 10000:.2f}%"


def weakest(row, key):
    return min((q[key] for q in row["blocks"]), default=None)


def fixed_prefix(m):
    return sum(v for year, v in m["annual"].items() if int(year) < 2026)
