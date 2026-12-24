"""Read-only paired views over the same closed receipts. No extra quotes or ledger cursor."""

from __future__ import annotations

from collections import Counter
import csv
from io import StringIO
from market_scope import require
from weekly_priority import PP, CORN, FUEL
from weekly_capacity import run

STUDY_START = "2026-12-25"
TOTALS = "priority-pp-risk.csv"
TRACES = "priority-pp-signals.csv"
SCOPES = {"仅聚丙烯": (PP,), "三条共用": (PP, CORN, FUEL)}
COSTS = {"base": "基础", "stress": "加压"}
POLICIES = ("0.10%", "0.15%")


def format_cash(value):
    return "" if value is None else f"{value / 100:.2f}"


def path(rows, ends, names, case, expanded):
    events = []
    account = run(rows, ends, names, True, case, expanded=expanded, events=events)
    p = 0
    counts = Counter()
    previous = Counter()
    out = {}
    for end in ends:
        step = account[end]
        first = p
        while p < len(events) and events[p][0] <= end:
            counts[events[p][1], events[p][-1]] += 1
            p += 1
        week = events[first:p]
        require(p == step["signals"], "PP_SIGNAL_COUNT")
        require(
            sum(v for (k, action), v in counts.items() if action in ("成交", "重试成交")) == step["opened"], "PP_OPEN"
        )
        require(
            sum(v for (k, action), v in counts.items() if action in ("超预算", "保证金不足")) == step["blocked"],
            "PP_BLOCK",
        )
        require(step["net"] == step["mark"] + step["realized"], "PP_CASH")
        delta = {k: step[k] - previous[k] for k in ("days", "opened", "closed", "net", "fee", "slip", "breach")}
        out[end] = (step, delta, week)
        previous = step
    require(p == len(events), "PP_GAP")
    return out


def csv_buffer(header):
    stream = StringIO()
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(header.split())
    return stream, writer


def report(series, ends):
    rows = [row for row in series if row["day"] >= STUDY_START]
    dates = [r["day"] for r in rows]
    require(dates == sorted(set(dates)) and ends == sorted(set(ends)), "PP_ORDER")
    table, writer = csv_buffer(
        "周五 组合 成本 聚丙烯预算 同起点 本周交易日 本周聚丙烯信号 本周聚丙烯预算拦截 本周开仓 本周平仓 本周费用滑点元 本周净变化元 本周相对基准元 "
        "累计开仓 累计平仓 累计手续费元 累计滑点元 累计已实现元 未平仓浮动元 含浮动净额元 相对基准元 日末最大回撤元 超限笔数 持仓合约"
    )
    detail, log = csv_buffer(
        "周五 组合 成本 聚丙烯预算 交易日 规则 合约 首腿方向 事前风险元 检查前权益元 适用限额元 结果"
    )
    lines = [
        "### 聚丙烯单笔风险预算对照",
        "",
        f"同从 {STUDY_START} 交易日起空仓计分，各用 100 万元。只比较原区间回摆。基准取 1,000 元与权益的 0.10% 中较小者，对照取 1,500 元与 0.15% 中较小者。原聚丙烯观察的起点不变。三条共用时，玉米和燃料油双腿仍用原限额，燃料油保留原价带重试。",
        "",
    ]
    if rows:
        lines.extend(
            [
                "| 组合 | 聚丙烯预算 | 本周净变化 | 累计开仓 / 平仓 | 含浮动净额 | 相对基准 | 加压后相对基准 | 日末最大回撤 | 亏损超限 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
    else:
        lines.append("尚无同一起点的新增行情。")
    histories = {
        (name, case, b): path(rows, ends, names, case, bool(b))
        for name, names in SCOPES.items()
        for case in COSTS
        for b in (0, 1)
    }
    for end in ends:
        if end < STUDY_START:
            continue
        for scope in SCOPES:
            for case, title in COSTS.items():
                baseline, reference, _ = histories[scope, case, 0][end]
                for index, policy in enumerate(POLICIES):
                    item, delta, week = histories[scope, case, index][end]
                    key = [end, scope, title, policy]
                    pp = [e for e in week if e[1] == PP]
                    cost = delta["fee"] + delta["slip"]
                    change = item["net"] - baseline["net"]

                    def money(v):
                        return format_cash(v) if item["days"] else ""

                    writer.writerow(
                        [
                            *key,
                            STUDY_START,
                            delta["days"],
                            len(pp),
                            sum(e[-1] == "超预算" for e in pp),
                            delta["opened"],
                            delta["closed"],
                            money(cost),
                            money(delta["net"]),
                            money(delta["net"] - reference["net"]),
                            item["opened"],
                            item["closed"],
                            *[money(item[k]) for k in ("fee", "slip", "realized", "mark", "net")],
                            money(change),
                            money(item["dd"]),
                            item["breach"],
                            item["contract"],
                        ]
                    )
                    for day, rule, symbol, side, risk, before, cap, action in week:
                        require(rule == PP or cap is None or cap <= 100000, "PP_ONLY")
                        log.writerow(
                            [
                                *key,
                                day,
                                rule,
                                symbol,
                                "多" if side == 1 else "空",
                                format_cash(risk),
                                format_cash(before),
                                format_cash(cap),
                                action,
                            ]
                        )
                    if case == "base" and end == ends[-1] and rows:
                        stressed = (
                            histories[scope, "stress", index][end][0]["net"]
                            - histories[scope, "stress", 0][end][0]["net"]
                        )
                        lines.append(
                            f"| {scope} | {policy} | {money(delta['net'])} | {item['opened']} / {item['closed']} | {money(item['net'])} | {money(change)} | {money(stressed)} | {money(item['dd'])} | {item['breach']} |"
                        )
    lines.extend(
        [
            "",
            f"[同日起点逐周比较]({TOTALS}) · [各次信号和拦截原因]({TRACES})。相对基准按相同成本逐周计算，包含未平仓变化。共用资金的机会冲突单列，不能把各账户收益相加。",
            "",
        ]
    )
    return lines, table.getvalue().encode("utf-8-sig"), detail.getvalue().encode("utf-8-sig")
