"""Display conventions. Monetary fields are fen unless formatted for a table."""

from __future__ import annotations
from session_source import NAMES_BY_SLOT
from session_ledger import ALL

TYPES = {"annual": "年度择一对照", "ridge": "逐年估计", "fixed": "固定假设"}
SCENARIO = {
    "base": "基础",
    "double": "双倍滑点",
    "stress": "费用和滑点加压",
    "delay": "晚十五分钟",
    "combined": "延迟并加压",
    "shorter": "提前退出",
    "longer": "延后退出",
    "reverse": "反向",
    "thin": "薄量盈利归零",
}
EXIT = {"stop": "止损", "roll": "换月", "cut": "年末或截止", "time": "到期", "flat": "当日退出", "target": "止盈"}
FAILED = {
    "sample": "笔数不足",
    "years": "盈利年数不足",
    "ending": "近两年未分别盈利",
    "without_three": "去前三笔未盈利",
    "direction": "没有超过反向",
    "funded": "保证金不足",
    "budget": "存在超限",
    "frequency": "年度交易分布不足",
    "halves": "盈利半年不足",
    "periods": "分段收益不足",
    "stress_test": "近两年加压未盈利",
    "concentration": "最佳年份占比过高",
    "blocks": "未通过区块重采样",
    "family": "未通过150项校正",
    "simultaneous": "未通过1000项敏感性",
    "complete": "持仓无法可靠结算",
    "stress_ex3": "加压去前三笔未盈利",
    "diagnostic": "仅作择时对照",
    **{k: t + "未盈利" for k, t in SCENARIO.items()},
}
PICK = "按过去完整年份的资金和压力结果，每年每个品种最多挑一条固定规则。没有满足条件的规则时全年空仓。"


def describe(p, tag):
    item = ALL.get(tag)
    if not item:
        return ("跨时段", "年度择一", "按年择一或空仓", PICK)
    return (NAMES_BY_SLOT[item.slot], item.style, *item.text(p))


def label(record):
    if record["kind"] == "annual":
        return "对照"
    a = record["metrics"]["base"]
    if not a["trades"]:
        return "无成交"
    if record["test"]["strong"]:
        return "历史通过，待新增验证"
    if a["net"] <= 0:
        return "扣费后未盈利"
    if record["test"]["pre"]:
        return "统计证据不足"
    return "未过稳定性要求"


def why(record):
    return "、".join(
        FAILED[k] for k in record["test"]["failed"] if record["bounds"] or k not in ("blocks", "family", "simultaneous")
    )


def money(n):
    if n is None:
        return ""
    a, b = divmod(abs(n), 100)
    return f"{'-' if n < 0 else ''}{a}.{b:02d}"


def bound(record, which):
    return min((b[which] for b in record["bounds"]), default=None)
