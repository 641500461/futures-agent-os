"""Delta columns for each complete week. Only real settlements and costs charged so far are used."""

from __future__ import annotations
from io import StringIO
import csv

from market_scope import NAMES, PRODUCTS, require
from specialized_rules import studies

LABELS = {"base": "基础", "stress": "加压", "delay": "延迟", "combined": "延迟并加压"}
COUNTS = (
    "signals",
    "occupied_signals",
    "budget",
    "capital",
    "band",
    "empty",
    "opened",
    "closed",
    "breach",
    "gap",
    "occupied",
    "idle",
    "unavailable",
)
SUMS = ("fee", "slip", "realized", "mark", "net")


def difference(now, previous, dates):
    change = {k: now[k] - previous.get(k, 0) for k in COUNTS + SUMS}
    require(now["days"] - previous.get("days", 0) == len(dates), "WEEK_COUNT")
    require(min(change[k] for k in (*COUNTS, "fee", "slip")) >= 0, "NEGATIVE_COUNT")
    require(change["signals"] == sum(change[k] for k in COUNTS[1:7]), "ACTIVITY_DELTA")
    require(
        len(dates)
        == sum(change[k] for k in ("occupied", "idle", "unavailable", "budget", "capital", "band", "empty", "opened")),
        "DAYS_DELTA",
    )
    require(now["opened"] - now["closed"] == int(bool(now["open_from"])), "OPEN_DELTA")
    require(change["realized"] + change["mark"] == change["net"], "CHANGE_BALANCE")
    require(bool(dates) or not any(change.values()), "HOLIDAY_DELTA")
    return change


def digest(weeks):
    buf = StringIO()
    table = csv.writer(buf, lineterminator="\n")
    table.writerow(
        "周五 交易日数 品种 代码 规则 标识 情景 本周信号 占仓信号 预算拦截 保证金不足 价格越界 时段无成交 开仓 平仓 实际亏损超限 跳空或价差穿透 占仓日 空仓无信号日 空仓条件不可用日 本周手续费元 本周滑点元 已实现变化元 浮动变化元 本周净变化元 持仓起日 累计已平仓 累计已实现元 当前持仓浮动元 累计净额元 日末最大回撤元 累计已实现去前三笔元".split()
    )
    previous = {}
    latest = {}

    def money(v):
        return f"{v / 100:.2f}"

    for friday, dates, snapshot in weeks:
        latest = {}
        for p in PRODUCTS:
            for rule in studies(p, True):
                name = p + "/" + rule.key
                latest[name] = {}
                for case, label in LABELS.items():
                    a = snapshot[name][case]
                    delta = difference(a, previous.get(name, {}).get(case, {}), dates)
                    latest[name][case] = delta
                    table.writerow(
                        [
                            friday,
                            len(dates),
                            NAMES[p],
                            p,
                            rule.title,
                            rule.key,
                            label,
                            *[delta[k] for k in COUNTS],
                            *[money(delta[k]) for k in SUMS],
                            a["open_from"],
                            a["closed"],
                            *[money(a[k]) for k in ("realized", "mark", "net", "dd", "ex3")],
                        ]
                    )
        previous = snapshot
    return buf.getvalue().encode("utf-8-sig"), latest


def headline(info, changes):
    if not changes:
        return "周末结算后，这里将列出新增交易日、开平仓、未成交原因和亏损超限。"
    if not info["added"]:
        return "最近一周无新增交易日，未增加交易或结算，已有持仓和以前的记录保持不变。"
    days = info["added"]
    rows = [group["base"] for group in changes.values()]

    def total(k):
        return sum(r[k] for r in rows)

    return (
        f"最近一周新增 {len(days)} 个交易日（{'、'.join(days)}）。72 条规则的独立基础账户里共记录 {total('signals')} 个信号，"
        f"其中已有持仓或当日刚平仓 {total('occupied_signals')} 个，预算拦截 {total('budget')} 个，保证金不足 {total('capital')} 个，"
        f"价格越界 {total('band')} 个，时段无成交 {total('empty')} 个。"
        f"本周开仓 {total('opened')} 笔，平仓 {total('closed')} 笔，实际亏损超过事前预算 {total('breach')} 笔。"
        "同日、同合约的信号可能重合。"
    )
