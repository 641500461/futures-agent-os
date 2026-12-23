"""Base ledger, all cost cases, roll and choice tables and portable data for the offline viewer."""

from __future__ import annotations
from collections import Counter
from io import StringIO
import csv
import argparse

from session_source import STUDY, PRODUCTS, NAMES, CASES, SPEC, stamp, prior, publish, read, require
from session_eval import results, calculate
from session_ledger import ALL, FIXED, tape, time_of
from session_learning import locked
from session_labels import SCENARIO, TYPES, EXIT, money, label, describe, why, bound
from session_reconcile import account

HEAD = "品种 代码 实验 规则 时段 方式 名称"
HEADS = {
    "summary": HEAD
    + " 开始 结束 原始信号 占仓信号 预算拦截 保证金不足 价格越界 时段无量 笔数 跨日 胜率% 盈利因子 毛额元 手续费元 滑点元 净额元 收益率% 日末最大回撤元 日末回撤% 预算超限数 盈利年数 去前三笔元 去最佳年元 双倍滑点元 加压元 延迟元 延迟并加压元 提前退出元 延后退出元 反向元 薄量盈利归零元 加压去前三笔元 单项下界元 150项下界元 1000项下界元 结论 未过项 假设",
    "yearly": HEAD
    + " 年份 成交笔数 跨日 毛额元 手续费元 滑点元 净额元 加压元 延迟元 延迟并加压元 年末权益元 实际使用规则",
    "cases": HEAD + " 情景 笔数 跨日 净额元 毛额元 手续费元 滑点元 薄量扣减元 日末最大回撤元 超限笔数 去前三笔元",
    "trades": HEAD
    + " 序号 实际规则 合约 方向 信号截止 入场交易日 入场北京时间 退出交易日 退出北京时间 原因 持仓跨日数 入场前权益元 预算元 风险估计元 预留保证金及费用元 毛额元 开仓费元 平仓费元 入场滑点元 退出滑点元 净额元 退出后权益元 同根双触及 跳过止损 超限 薄量",
    "comparison": "品种 代码 波段规则 名称 同入场笔数 跨日数 波段净额元 相同入场日内退出元 差额元 波段更好 波段更差 相同 独立日内笔数 独立日内净额元",
    "selection": "品种 代码 评估年 训练截至 候选规则 名称 训练成交 训练净额元 训练加压元 训练延迟元 训练去前三笔元 合格 选择 评估年净额元 评估年加压元",
    "models": "品种 代码 评估年 训练截至 规则 时段 方式 多头训练项 空头训练项 两侧可用 方向信号 成交 净额元 加压元",
    "coverage": "品种 代码 年份 交易日 5分钟根数 15分钟根数 换月数 预热日 换月排除 年末排除 三时点完整日 可判时点",
    "rolls": "品种 代码 换月交易日 原主力 新主力",
    "bootstrap": HEAD + " 区块日数 重采样次数 不盈利次数 单项下界元 150项下界元 1000项下界元",
}


def emit(name, rows, check):
    header = HEADS[name].split()
    output = StringIO()
    table = csv.writer(output, lineterminator="\n")
    table.writerow(header)
    for row in rows:
        require(len(row) == len(header), "ROW_SIZE_" + name)
        table.writerow(row)
    publish(STUDY / (name + ".csv"), output.getvalue().encode("utf-8-sig"), check)


def summary_row(head, record, description):
    m = record["metrics"]
    a = m["base"]
    counts = Counter(a["stages"])
    return [
        *head,
        a["first"],
        a["last"],
        record["signals"],
        record["blocked_by_position"],
        *[counts[k] for k in ("budget", "capital", "band", "empty")],
        a["trades"],
        a["overnight_trades"],
        a["winrate"],
        a["factor"],
        *[money(a[k]) for k in ("gross", "fee", "slip", "net")],
        a["pct"],
        money(a["dd"]),
        a["dd_pct"],
        a["breach"],
        record["positive_years"],
        money(a["ex3"]),
        money(record["omit_best_year"]),
        *[money(m[k]["net"]) for k in CASES[1:]],
        money(m["stress"]["ex3"]),
        *[money(bound(record, k)) for k in ("low", "corrected", "joint")],
        label(record),
        why(record),
        description,
    ]


def display_order(record):
    # Ex-post reading order only. Never enters training or the weekly cursor.
    m = record["metrics"]
    a = m["base"]
    return (
        record["test"]["strong"],
        record["test"]["pre"],
        a["trades"] >= 30,
        a["trades"] > 0,
        min(a["net"], m["stress"]["net"], m["combined"]["net"], a["ex3"]),
        a["net"],
        record["tag"],
    )


def sparse(group):
    return [[n, val] for n, val in enumerate(group.net) if val]


def export_rule(p, tag, record, rows, plan, tables, stat):
    kind, books, signals, forecasts = calculate(p, rows, plan, tag)
    require(record["kind"] == kind and record["signals"] == signals, "OUTCOME_DIFFERENCE")
    slot, style, title, description = describe(p, tag)
    head = [NAMES[p], p, TYPES[kind], tag, slot, style, title]
    m = record["metrics"]
    a = m["base"]
    for c, b in books.items():
        values = account(p, c, b)
        stat["account_scenarios"] += 1
        stat["charged_trades"] += values["executions"]
        require(b.metric == m[c], "CASH_DIFFERENCE")
        t = m[c]
        tables["cases"].append(
            [
                *head,
                SCENARIO[c],
                t["trades"],
                t["overnight_trades"],
                *[money(t[k]) for k in ("net", "gross", "fee", "slip", "penalty", "dd")],
                t["breach"],
                money(t["ex3"]),
            ]
        )
    tables["summary"].append(summary_row(head, record, description))
    for q in record["bounds"]:
        tables["bootstrap"].append(
            [*head, q["width"], q["draws"], q["below"], *[money(q[k]) for k in ("low", "corrected", "joint")]]
        )
    book = books["base"]
    fills = []
    by_year = {yr: Counter() for yr in a["annual"]}
    for j, trade in enumerate(book.orders, 1):
        limit = trade.cap
        v = trade.priced
        leg = trade.leg
        day = book.days[trade.begin]
        end = book.days[trade.end]
        yr = day[:4]
        gross = sum(z[0] for z in leg.marks)
        paid = v.fee_in + v.fee_out
        slip = v.slip_in + v.slip_out
        after = trade.before + v.net
        n = trade.end - trade.begin
        side = "多" if trade.side > 0 else "空"
        close = EXIT[leg.reason]
        when = day + " " + time_of(ALL[trade.key])
        tables["trades"].append(
            [
                *head,
                j,
                trade.key,
                trade.months[0],
                side,
                when,
                day,
                stamp(leg.start),
                end,
                stamp(leg.end),
                close,
                n,
                *[
                    money(val)
                    for val in (
                        trade.before,
                        limit,
                        trade.risk,
                        trade.reserve,
                        gross,
                        v.fee_in,
                        v.fee_out,
                        v.slip_in,
                        v.slip_out,
                        v.net,
                        after,
                    )
                ],
                leg.tie,
                leg.gap,
                int(-v.net > limit),
                leg.thin,
            ]
        )
        by_year[yr].update(trades=1, overnight=int(n > 0), gross=gross, fee=paid, slip=slip, net=v.net)
        fills.append(
            [
                trade.key,
                trade.months[0],
                side,
                stamp(leg.start),
                stamp(leg.end),
                end,
                close,
                n,
                limit,
                trade.risk,
                gross,
                v.fee_in,
                v.fee_out,
                v.slip_in,
                v.slip_out,
                v.net,
                leg.gap,
                leg.tie,
                leg.thin,
                trade.begin,
                trade.end,
                after,
            ]
        )
    balance = prior.START
    for yr, items in by_year.items():
        require(items["trades"] == a["counts"][yr] and items["net"] == a["annual"][yr], "YEAR_ARITHMETIC")
        balance += items["net"]
        selected = tag if kind != "annual" else plan[yr]["choice"]["selected"] or "空仓"
        tables["yearly"].append(
            [
                *head,
                yr,
                items["trades"],
                items["overnight"],
                *[money(items[q]) for q in ("gross", "fee", "slip", "net")],
                *[money(m[c]["annual"][yr]) for c in ("stress", "delay", "combined")],
                money(balance),
                selected,
            ]
        )
        if kind == "ridge":
            up, down = plan[yr]["models"][tag]
            n = sum(v is not None and max(v) > 0.05 and v[0] != v[1] for d, v in forecasts.items() if d[:4] == yr)
            tables["models"].append(
                [
                    NAMES[p],
                    p,
                    yr,
                    plan[yr]["through"],
                    tag,
                    slot,
                    style,
                    up["n"],
                    down["n"],
                    int(up["active"] and down["active"]),
                    n,
                    items["trades"],
                    money(items["net"]),
                    money(m["stress"]["annual"][yr]),
                ]
            )
    require(balance == book.cash, "LAST_CASH")
    return dict(
        key=tag,
        name=title,
        why=description,
        kind=kind,
        style=style,
        slot=slot,
        status=label(record),
        reason=why(record),
        first=a["first"],
        last=a["last"],
        signals=signals,
        occupied=record["blocked_by_position"],
        days=len(book.days),
        base=a,
        stress=m["stress"]["net"],
        combined=m["combined"]["net"],
        stressEx=m["stress"]["ex3"],
        withoutYear=record["omit_best_year"],
        positiveYears=record["positive_years"],
        cases={SCENARIO[k]: v["net"] for k, v in m.items()},
        annualStress=m["stress"]["annual"],
        bounds=[bound(record, k) for k in ("low", "corrected", "joint")],
        path=sparse(book),
        stressPath=sparse(books["stress"]),
        fills=fills,
    )


def market_tables(p, plan, data, coverage, tables, check, stat):
    raw = tape(p)
    result = data["records"]
    contexts = coverage["markets"][p]
    offers = []
    for tag, r in result.items():
        offers.append(export_rule(p, tag, r, raw, plan, tables, stat))
    for year, choice in plan.items():
        option = choice["choice"]
        for key, s in option["candidates"].items():
            used = key == option["selected"]
            m = result[key]["metrics"]
            tables["selection"].append(
                [
                    NAMES[p],
                    p,
                    year,
                    choice["through"],
                    key,
                    describe(p, key)[2],
                    s["trades"],
                    *[money(s[k]) for k in ("net", "stress", "delay", "ex3")],
                    int(s["eligible"]),
                    int(used),
                    money(m["base"]["annual"][year]),
                    money(m["stress"]["annual"][year]),
                ]
            )
    for tag, v in data["holding"].items():
        m = result[tag.replace("_swing", "_day")]["metrics"]["base"]
        tables["comparison"].append(
            [
                NAMES[p],
                p,
                tag,
                describe(p, tag)[2],
                v["trades"],
                v["overnight"],
                money(v["wave"]),
                money(v["flat"]),
                money(v["diff"]),
                v["improved"],
                v["worse"],
                v["same"],
                m["trades"],
                money(m["net"]),
            ]
        )
    for year, v in contexts["annual"].items():
        c = Counter(v)
        tables["coverage"].append(
            [
                NAMES[p],
                p,
                year,
                *[c[k] for k in ("days", "five", "quarters", "rolls", "warm", "roll", "end", "ready", "slots")],
            ]
        )
    for d, a, b in contexts["rolls"]:
        tables["rolls"].append([NAMES[p], p, d, a, b])
    preferred = max((result[t.tag] for t in FIXED), key=display_order)["tag"]
    ranking = [r["tag"] for r in sorted(result.values(), key=display_order, reverse=True)]
    offers.sort(key=lambda i: (["fixed", "ridge", "annual"].index(i["kind"]), ranking.index(i["key"])))
    require(offers[0]["key"] == preferred, "READING_ORDER")
    return dict(
        code=p,
        name=NAMES[p],
        preferred=preferred,
        dates=[r[0] for r in raw],
        offers=offers,
        coverage=contexts,
        choice={k: v["choice"]["selected"] for k, v in plan.items()},
        comparison=data["holding"],
    )


def run(check=False):
    tables = {k: [] for k in HEADS}
    summary = results()
    coverage = read(STUDY / "coverage.json")
    stat = Counter()
    for p in PRODUCTS:
        market = market_tables(p, locked(p), summary[p], coverage, tables, check, stat)
        publish(STUDY / "products" / (p + "-result.json"), market, check)
    require(
        len(tables["summary"]) == (SPEC["fixed"] + SPEC["adaptive"] + len(PRODUCTS))
        and len(tables["cases"]) == len(CASES) * len(tables["summary"]),
        "REQUIRED_SUMMARY",
    )
    for name, rows in tables.items():
        emit(name, rows, check)
    data = dict(counts={k: len(v) for k, v in tables.items()}, audited=stat)
    publish(STUDY / "exports.json", data, check)
    print(data)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    run(a.parse_args().check)
