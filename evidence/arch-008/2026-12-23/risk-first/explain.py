"""Cost attribution on already frozen results. No parameter search or new simulated path."""

from __future__ import annotations

import argparse
from collections import Counter
from math import ceil

from riskbase import NAMES, LABELS, POOLS, require
from ledger import load, clock
from study import packed, archive, output
from check_exports import table, read_trades, as_fen
from candidate_trace import FIELDS, paired, training
from publish import GROUPS, REASONS, EXIT, csv_file, money, raw, write

MARKETS = {
    "trend": ("趋势", {"-1": "下行", "0": "震荡", "1": "上行"}),
    "volatility": ("波动", {"-1": "低", "0": "常态", "1": "高"}),
    "side": ("方向", {"-1": "空", "1": "多"}),
    "kind": ("离场", EXIT),
}
HEADINGS = {"known": "2021 年起的全期样本", "recent": "2024 年起的近期观察"}


def table_text(head, rows):
    lines = ["|" + "|".join(head) + "|", "|---|" + "---:|" * (len(head) - 1)]
    for record in rows:
        text = list(map(str, record))
        require(len(text) == len(head) and not any("|" in v or "\n" in v for v in text), "REPORT_COLUMNS")
        lines.append("|" + "|".join(text) + "|")
    return "\n".join(lines)


def quantify(values):
    return [sorted(values)[ceil(q * len(values)) - 1] for q in (0.1, 0.5, 0.9)] if values else [None] * 3


def risk_on_candidates(p, days, receipts, info):
    """Locate one-lot constraints before using any fill prices. Results cannot alter a decision."""
    gates = []
    stats = Counter()
    clock_by_label = {LABELS[c]: clock(c) for c in POOLS[p]}
    executed = {x["交易日"]: x for x in receipts}
    require(len(executed) == len(receipts), "ONE_FILL_PER_DATE")
    equity = info["start"]
    for day in days:
        deal = executed.get(day.date)
        for code, event in day.events.items():
            side, state = event.scores[1]
            if not side or not state:
                continue
            if deal and clock(code) > clock_by_label[deal["规则"]]:
                stats["already"] += 1
                continue
            cap = min(100000, equity // 1000, 1000000, equity // 100)
            g = event.primary.gate
            gates.append(g.risk)
            if g.risk > cap:
                stats["risk"] += 1
                stats["also_no_reward"] += int(g.reward <= 0)
            elif g.margin > 100000000 or g.capital > equity:
                stats["funds"] += 1
            elif g.reward <= 0:
                stats["reward"] += 1
            else:
                stats["submitted"] += 1
        if deal:
            require(equity == as_fen(deal["入场前权益元"]), "START_EQUITY")
            equity += as_fen(deal["净额元"])
    require(equity == info["finish"] and len(receipts) == info["trades"], "END_EQUITY")
    s = Counter(info["stages"])
    require(all(stats[k] == s[k] for k in ("risk", "reward", "funds", "already", "submitted")), "RISK_COUNTS")
    require(len(gates) == s["raw"] - s["veto"] - s["already"], "AVAILABLE_SIGNALS")
    return len(gates), quantify(gates), stats


def erosion(rows, m):
    v = Counter()
    for t in rows:
        gross, fee, net = (as_fen(t[k + "元"]) for k in ("毛利", "手续费", "净额"))
        v["gross"] += int(gross > 0)
        v["fee"] += int(gross - fee > 0)
        v["net"] += int(net > 0)
        v["gain"] += gross
        v["cost"] += fee + as_fen(t["滑点元"])
    require(v["net"] == m["wins"] and v["gain"] == m["gross"] and v["gain"] - v["cost"] == m["net"], "WIN_COUNTS")
    return v


def buckets(group, p, view):
    out = []
    axes = {**MARKETS, "code": ("入场规则", {k: LABELS[k] for k in POOLS[p]})}
    for kind, (name, labels) in axes.items():
        parts = view["mix"][kind]
        require(set(parts) <= set(labels), "UNKNOWN_ATTRIBUTION")
        n = net = wins = 0
        for key, label in labels.items():
            item = Counter(parts.get(key, {}))
            out.append([GROUPS[group], NAMES[p], p, name, label, item["n"], item["wins"], raw(item["net"])])
            n += item["n"]
            wins += item["wins"]
            net += item["net"]
        b = view["metrics"]["base"]
        require((n, wins, net) == (b["trades"], b["wins"], b["net"]), "ATTRIBUTION")
    return out


def section(g, products, daily, ledger, groups):
    lines = ["## " + HEADINGS[g]]
    coverage = []
    net = []
    gate = []
    risk = []
    fee = []
    regimes = []
    lower = []
    quality = []
    names = [p for p in NAMES if p in products]
    view = "recent" if g == "recent" else "all"
    for p in names:
        details = products[p][view]
        q = details["health"]
        scenario = details["metrics"]
        b = scenario["base"]
        s = Counter(b["stages"])
        z = Counter(details["pairs"])
        bounds = {x["block"]: x["low"] for x in details["bounds"]}
        tag = NAMES[p]
        window = [d for d in daily[p] if q["first"] <= d.date <= q["last"]]
        payments = [v for v in ledger[p] if q["first"] <= v["交易日"] <= q["last"]]
        require(len(window) == q["days"] == b["days"], "TRADE_CALENDAR")
        check_count, quantiles, v = risk_on_candidates(p, window, payments, b)
        bill = erosion(payments, b)
        groups.extend(buckets(g, p, details))
        coverage.append(
            [tag, q["days"], q["full"], q["prior"], q["contracts"], q["rolls"], s["data"], s["silent"], b["idle"]]
        )
        net.append(
            [
                tag,
                b["trades"],
                money(b["net"]),
                money(scenario["stress"]["net"]),
                money(scenario["later"]["net"]),
                money(scenario["combined"]["net"]),
                money(scenario["loose"]["net"]),
                money(scenario["tight"]["net"]),
            ]
        )
        gate.append(
            [
                tag,
                s["raw"],
                s["veto"],
                s["already"],
                s["risk"],
                s["funds"] + s["reward"],
                s["submitted"],
                s["expired"],
                s["band"],
                s["gap_before"] + s["no_print"],
                s["filled"],
            ]
        )
        risk.append([tag, check_count, *[money(x, False) for x in quantiles], s["risk"], v["also_no_reward"]])
        fee.append(
            [
                tag,
                money(b["gross"]),
                money(b["fee"], False),
                money(b["slip"], False),
                money(b["net"]),
                bill["gross"],
                bill["fee"],
                bill["net"],
            ]
        )
        regimes.append(
            [
                tag,
                scenario["unfiltered"]["trades"],
                b["trades"],
                z["avoided_wins"],
                z["avoided_losses"],
                z["swapped"],
                z["added"],
                money(z["effect"]),
            ]
        )
        half = list(b["halves"].values())
        lower.append(
            [
                tag,
                f"{sum(x > 0 for x in half)}/{len(half)}",
                money(b["ex3"]),
                money(bounds[10]),
                money(bounds[20]),
                money(b["dd"], False),
                b["breach"],
                b["jump"],
            ]
        )
        quality.append([tag, "、".join(REASONS[k] for k in details["failed"]) or "本段通过"])
    lines += [
        "### 从方向触发到成交",
        table_text(
            [
                "品种",
                "方向",
                "状态不符",
                "已开过",
                "风险",
                "资金或目标",
                "可尝试",
                "等待失效",
                "越界",
                "缺线或无量",
                "成交",
            ],
            gate,
        ),
        "方向数扣除状态、已有开仓、风险、资金与目标筛除即为可尝试数。可尝试数扣除等待及价格原因即为成交数。只有此处各行可以逐品种解释，跨品种共享资金还存在时间冲突。",
        "### 一手风险的分布",
        table_text(
            ["品种", "可算风险次数", "第 10 百分位", "中位数", "第 90 百分位", "超预算", "其中目标也不足"], risk
        ),
        "样本取有方向、符合状态、当日尚未成交的候选。用信号时预定的最差入场和加压成本计算一手风险。超预算是首个终止原因，部分还会因目标不足被拒绝。分位数按可观测次序取值。",
        "### 实际成交的成本",
        table_text(["品种", "毛利", "手续费", "滑点", "净额", "毛利正笔数", "扣费后正", "再扣滑点后正"], fee),
        "同一批成交按毛利、扣除手续费、再扣滑点依次计算。正笔数减少衡量成本吞掉的盈利交易，总额还受亏损交易成本影响。",
        "### 预定的扰动试验",
        table_text(["品种", "主笔数", "主净额", "成本加压", "等五分钟", "两者叠加", "幅度八折", "幅度加两成"], net),
        "### 行情状态过滤的效果",
        table_text(
            ["品种", "去过滤笔数", "保留笔数", "少做的赢单", "少做的亏单", "换信号日", "新增日", "净额变化"], regimes
        ),
        "金额变化等于有过滤减无过滤。两组只在一边成交的日期与同日替换信号分开。打平交易不列入赢单或亏单。各路径独立更新资金，差异包括后续可用预算的变化。",
        "### 稳定性与损失",
        table_text(
            ["品种", "盈利半年", "去前三笔", "10 日下界", "20 日下界", "日末回撤", "实际超限", "跳空止损"], lower
        ),
        "下界为各自 20,000 次分块重采样的 0.5% 分位。超限指实现亏损超过事前账户上限。跳空包括未超限的情况。",
        "### 可用的日盘与高周期",
        table_text(
            ["品种", "交易日", "完整日盘", "可用日周线", "交割月", "换月", "不足时点", "无触发", "最长空仓日"], coverage
        ),
        "资料不足和无触发按观察时点计，完整日盘和可用日周线按交易日计。空仓指该日没有成交，最长空仓按连续交易日统计。",
        "### 没通过的预定条件",
        table_text(["品种", "未满足项目"], quality),
    ]
    return lines


def diagnostic(known):
    walk = []
    byyear = []
    for p in NAMES:
        x = known[p]
        w = x["walk"]
        wm = w["metrics"]
        n = sum(a["choice"] is not None for a in w["log"])
        v = wm["base"]
        walk.append(
            [
                NAMES[p],
                len(w["log"]),
                n,
                len(w["log"]) - n,
                v["trades"],
                money(v["net"]),
                money(wm["stress"]["net"]),
                money(wm["later"]["net"]),
                "通过" if w["passed"] else "未过",
            ]
        )
        annual = x["all"]["metrics"]["base"]["annual"]
        byyear.append([NAMES[p], *[money(annual.get(str(year))) for year in range(2021, 2027)]])
    return [
        "## 按半年向前滚动",
        "滚动对照从符合训练条件的时点中至多选一条。固定组合与滚动对照分开检查。空仓半年不从分母中删去。[逐个训练窗口](walk.csv)",
        table_text(["品种", "可评半年", "选到规则", "全期空仓的半年", "成交", "主净额", "加压", "延迟", "条件"], walk),
        "### 训练阶段首先卡在哪一步",
        "按路径与风险、笔数、分半年持续性、五情景均盈利、去掉最大盈利后仍为正的顺序，给每条规则只计一个首要原因。每品种每半年检查三条规则，全部通过后还要按预定顺序比较得分。",
        table_text(
            ["品种", "训练规则次", "路径风险", "笔数", "半年持续性", "五情景", "去最佳", "合格", "选用"],
            training(known),
        ),
        "## 各年主情景净额",
        "2026 年只到 12 月 21 日。没有成交的年份按零元计算。",
        table_text(["品种", *map(str, range(2021, 2027))], byyear),
    ]


def year_rows(name, calendar, receipts, metrics):
    """Include dates with no position. One account can trade several different products per day."""
    require(set(metrics["annual"]) == {d[:4] for d in calendar}, "YEAR_COVERAGE")
    require(all(t["交易日"] in calendar for t in receipts), "RECEIPT_CALENDAR")
    rows = []
    for y in sorted(metrics["annual"]):
        days = sorted(d for d in calendar if d.startswith(y))
        trades = [r for r in receipts if r["交易日"].startswith(y)]
        gross, fee, slip, net = (
            sum(as_fen(t[key]) for t in trades) for key in ("毛利元", "手续费元", "滑点元", "净额元")
        )
        require(net == gross - fee - slip == metrics["annual"][y], "YEAR_NET")
        require(len(trades) == sum(metrics["counts"][y + k] for k in ("H1", "H2")), "YEAR_COUNT")
        rows.append(
            [
                name,
                y,
                days[0],
                days[-1],
                len(days),
                len({t["交易日"] for t in trades}),
                len(trades),
                raw(gross),
                raw(fee),
                raw(slip),
                raw(net),
            ]
        )
    return rows


def generate():
    trades = read_trades(table("trades"))
    events = [FIELDS]
    groups = [["区间", "品种", "代码", "分组", "取值", "主情景笔数", "盈利笔数", "主净额元"]]
    lines = [
        "# 分品种复核记录",
        "金额以元计。每行独立一手，全部结果属于历史模拟。每个样本统计口径见[方法](METHOD.md)。同一笔交易会分别归入趋势、波动、方向、离场与规则五个维度，见[分组数据](by-state.csv)。各维度之间不可相加。",
    ]
    snapshot = packed(output("known"))
    record = snapshot["products"]
    daily = load(packed(archive("known"))["series"])
    events += paired("known", daily, snapshot)
    ledgers = {p: trades["known", p, "base"] for p in record}
    years = [
        [
            "主情景账户",
            "年份",
            "首日",
            "末日",
            "覆盖交易日",
            "有成交日",
            "笔数",
            "毛利元",
            "手续费元",
            "滑点元",
            "净额元",
        ]
    ]
    calendar = {d.date for seq in daily.values() for d in seq}
    years += year_rows("共享资金", calendar, trades["known", "portfolio", "base"], snapshot["joint"]["base"])
    for p in NAMES:
        years += year_rows(NAMES[p], {d.date for d in daily[p]}, ledgers[p], record[p]["all"]["metrics"]["base"])
    lines += diagnostic(record)
    for label in ("known", "recent"):
        lines += section(label, record, daily, ledgers, groups)
    return {
        "diagnostics.md": ("\n\n".join(lines) + "\n").encode(),
        "by-state.csv": csv_file(groups),
        "candidates.csv": csv_file(events),
        "yearly.csv": csv_file(years),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    write(generate(), check=parser.parse_args().check)
