"""Presentation helpers for the five-market study. Monetary ledgers remain in fen."""

from __future__ import annotations
import csv
from io import StringIO

from five_rules import CU, PP, PRODUCTS, IDEAS, NAMES, PREV, require
from rotation_exports import REASON
from rotation_report import terms, rolls
from spread_labels import CASELABEL, EXIT

MARKETS = {**NAMES, "first2": "聚丙烯与沪铜共用", "five": "五种共用"}
FAIL = {
    **REASON,
    "stress_ending": "加压后末两年未逐年盈利",
    "restarted": "2023 年重启后亏损、持平或风险不合格",
    "stress_individual": "加压单项下界未过",
    "stress_family": "加压多重比较未过",
    "stress_strong": "加压扩大比较未过",
}
EXITED = {**EXIT, "day": "日内离场", "shield": "浮盈不足离场", "fade": "三日未启动", "target": "两倍止盈"}
CASES = {**CASELABEL, "legging": "单腿恒等核对"}
TITLES = {"rolling": "按上年末重选", "focus": "各品种预设规则", "anchor": "原规则对照"}
FLOW = {
    "held": "已占仓",
    "budget": "超风险预算",
    "capital": "资金不足",
    "competing": "同日其他规则优先",
    "band": "开盘超价带",
    "empty": "无可用开盘",
    "trades": "成交",
}
ROLES = {
    "B0": "收缩突破",
    "B2": "普通回踩",
    "B1": "收缩回踩",
    "P5": "双周期月差",
    "PV": "月差过滤回踩",
    "peer": "相对强弱",
    "confirm": "同组确认",
    "aligned": "周线确认",
    "trend": "顺势",
    "reversal": "反转",
    "nr": "七日窄幅",
    "L0": "周初顺势",
    "T1": "趋势反转切换",
}
EN = {
    "B0": "首小时越过昨日高低，末 15 分钟不反向，前 20 日收盘变异系数处于近 40 窗低 30%。",
    "B1": "收缩突破后等 15 分钟回踩确认，最晚 11:30。",
    "B2": "首小时越过昨日高低，末 15 分钟不反向，等回踩后收回突破侧，最晚 11:30。",
    "P5": "早盘与日周方向一致，主力减后月价差同向，5 日变化不反向且 20 日变化同向。月差仅供判断。",
    "PV": "执行普通回踩。缺少月差资料，或月差方向与其 5 日变化均反向时放弃。",
    "PM": "10:00 先看双周期月差，无信号时才等经月差过滤的回踩。",
    "T1": "趋势效率高时做二十日突破，其他时候要求五日价格变化达到一个日均真实波幅，且早盘反向。",
    "L0": "周首交易日早盘方向与 20 日变化和已完成周线同向。",
    "peer": "周初用前 105 日关系扣除近 20 日同组走势，标准化偏离至少 1，与 24 日均线位置及早盘方向一致。",
    "confirm": "原规则要求再与同组调整后的动量同向。",
    "switch": "强趋势时做确认后的突破，其余时段做早盘单侧假突破后的反转。",
    "blend": "周初相对强弱优先，否则做收缩突破，方向冲突时空仓。",
    "aligned": "收缩突破与已完成周线同向。",
    "nr": "昨日为近七日最窄区间，首小时突破并与已完成周线同向。",
}
EX = {
    "hold": "保留原日末跟踪止损。",
    "lock": "日末盈利达到初始止损距离，下一交易日起止损至少保护至入场价。",
    "fade": "前三个持仓日的 14:30 均未达到半个初始止损距离，在第三天 14:45 退出。",
    "cap": "触及初始止损距离的两倍止盈，模糊时先止损。",
    "split": "月差分支用浮盈保护，回踩分支用三日未启动退出。",
    "day": "当天 14:45 起离场。",
    "shield": "14:30 浮盈不足一个初始止损距离，14:45 起离场。",
    "local": "按确认 K 线极值外一跳设保护，距离限于 0.4 至 0.8 倍日波幅。",
    "buffer": "计划损失额外预留前 60 天开盘跳空绝对值的第 95 百分位。",
}
for name, parts in {
    "local_shield": ("local", "shield"),
    "local_buffer": ("local", "buffer"),
    "protected": ("local", "buffer", "shield"),
}.items():
    EX[name] = "".join(EX[k] for k in parts)


def description(p, tag):
    if tag == "rolling":
        return "只按上年末之前的记录选规则，无合格规则的品种该年空仓。"
    if p not in PRODUCTS:
        return "共用一手，优先选择最早符合预算的信号，同一时刻优先计划风险较小者。"
    _, signal, ex = IDEAS[p][tag.split("-")[0]]
    return EN[signal] + EX[ex]


def title(p, tag):
    return TITLES[tag] if tag in TITLES else IDEAS[p][tag.split("-")[0]][0]


def meta(p, tag):
    tier = int(tag.split("-")[-1]) if "-" in tag else None
    return {
        "品种": MARKETS[p],
        "代码": p,
        "账户": tag,
        "规则": title(p, tag),
        "预算": f"{tier / 10000:.2f}%" if tier else "按品种",
    }


def amount(fen):
    return f"{fen / 100:.2f}" if fen is not None else ""


def low(blocks, key):
    return min((b[key] for b in blocks), default=None)


def facts(p):
    return dict(terms=terms(p), rolls=rolls(p), later=p == PP, buffer=p == CU)


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def filtered(filename):
    return [r for r in table(PREV / (filename + ".csv")) if r["品种"] in NAMES.values()]


def content(records):
    first, *rest = records
    out = StringIO(newline="")
    writer = csv.DictWriter(out, first, lineterminator="\n")
    writer.writeheader()
    writer.writerow(first)
    for r in rest:
        require(r.keys() == first.keys(), "COLUMNS")
        writer.writerow(r)
    return out.getvalue().encode("utf-8-sig")
