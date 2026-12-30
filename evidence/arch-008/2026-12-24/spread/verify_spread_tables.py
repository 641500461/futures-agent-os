"""Check public CSV, JSON and daily totals as a reader would, independent of the renderers."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from decimal import Decimal

from spread_source import HERE, PRODUCTS, TIERS, DAYS, START, read, require


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8-sig") as stream:
        r = csv.DictReader(stream)
        require(r.fieldnames and len(set(r.fieldnames)) == len(r.fieldnames), "HEADERS")
        for item in r:
            require(None not in item and all(v is not None for v in item.values()), "MISSING_FIELD")
            yield item


def key(row):
    return row["代码"], row["检验编号"]


def cents(value):
    number = Decimal(value) * 100
    require(int(number) == number, "CENTS")
    return int(number)


def money(row, *fields):
    return sum(cents(row[f]) for f in fields)


def check_trades(summary):
    books = defaultdict(list)
    for r in rows("trades"):
        tag = key(r)
        a = books[tag]
        before = money(r, "开仓前权益元")
        require((not a and before == START) or (a and a[-1][0] < r["决策交易日"] and a[-1][1] == before), "CASH_SERIES")
        require(r["进入时刻"] <= r["退出时刻"] and r["决策交易日"] <= r["退出交易日"], "ORDER")
        require(money(r, "风险限额元") >= money(r, "计划风险元") and before >= money(r, "保证金预留含开仓费元"), "CAP")
        amount = money(r, "净额元")
        require(amount == money(r, "首腿净额元") + cents(r["第二腿净额元"] or "0"), "LEG_NET")
        require(
            amount + before == money(r, "权益元") and bool(int(r["超预算"])) == (-amount > money(r, "风险限额元")),
            "ROW_BALANCE",
        )
        a.append((r["退出交易日"], before + amount, amount, money(r, "手续费元"), money(r, "滑点元"), int(r["超预算"])))
    require(books.keys() <= summary.keys(), "UNKNOWN_BOOK")
    for tag, r in summary.items():
        a = books[tag]
        require(len(a) == int(r["笔数"]), "EXPORT_FREQUENCY")
        for k, f in enumerate(("净额元", "手续费元", "滑点元"), 2):
            require(sum(v[k] for v in a) == money(r, f), "TICKET_TOTAL")
        require(sum(v[-1] for v in a) == int(r["超限笔数"]), "BREACH_TOTAL")
        best = sorted((v[2] for v in a if v[2] > 0), reverse=True)[:3]
        require(money(r, "净额元") - sum(best) == money(r, "去前三笔元"), "CONCENTRATION")
    return sum(map(len, books.values()))


def check_tiers():
    expected = Counter()
    for r in rows("increments"):
        k = (r["代码"], r["检验编号"].split("-")[0], r["预算比例"], r["情景"])
        require(k not in expected, "REPEATED_DELTA")
        expected[k] = money(r, "相对千元变化元")
        require(expected[k] == money(r, "新增净额元") - money(r, "挤掉净额元"), "ATTRIBUTION")
    seen = Counter()
    for r in rows("changes"):
        k = (r["代码"], r["规则"], r["预算"], r["情景"])
        require(k in expected and r["变化"] in ("新增", "挤掉"), "UNKNOWN_TIER")
        seen[k] += money(r, "对净变化贡献元")
    require(expected == seen and len(expected) == 1200, "ADDITIONS")
    for b in rows("budgets"):
        used = sum(int(b[f]) for f in ("持仓冲突", "超预算", "保证金不足", "进入撮合", "后续停止"))
        require(used == int(b["规则信号"]), "FUNNEL")
        require(int(b["进入撮合"]) == sum(int(b[k]) for k in ("超价带", "无共同开盘", "成交", "未能定价")), "ENTRY")


def verify_extras():
    # These supplementary files were produced after the initial screen. Check them across outputs.
    core = {(r["代码"], r["检验编号"], r["情景"]): r for r in rows("cases")}
    years = {(r["代码"], r["检验编号"], r["年度"]): r for r in rows("annual")}
    legs = {}
    for v in rows("leg-risk"):
        p, k, c, y = v["代码"], v["研究编号"], v["情景"], v["统计期"]
        net = money(v, "合计净额元")
        require(
            net == money(v, "首腿净额元", "第二腿净额元") == money(v, "首腿空向合计净额元", "首腿多向合计净额元"),
            "SPLIT",
        )
        require(int(v["笔数"]) == int(v["首腿多单"]) + int(v["首腿空单"]), "SIDE_COUNT")
        if y == "all":
            source = core[p, k, c]
            require(
                source["笔数"] == v["笔数"]
                and money(source, "净额元") == net
                and money(source, "日末最大回撤元") == money(v, "日末回撤元"),
                "LEG_TOTAL",
            )
        else:
            require(money(years[p, k, y], "全年元" if c == "基础成本" else "加压元") == net, "LEG_YEAR")
        legs[p, k, c, y] = net
    require(len(legs) == 10180, "LEG_COUNT")
    spans = set()
    for v in rows("control-summary"):
        year = v["起始日"][:4]
        net = money(v, "净额元")
        require(money(v, "手续费元", "滑点元", "流动性扣减元") + net == money(v, "毛额元"), "OTHER_COSTS")
        require(sum(cents(v[f"{y}净额元"] or "0") for y in range(2021, 2027)) == net, "OTHER_YEARS")
        require(int(v["成交"]) == int(v["空生猪"]) + int(v["多生猪"]) and int(v["未能定价"]) == 0, "OTHER_ORDERS")
        if v["规则"] == "比价信号·双腿":
            q = core["DCE.lh", "walk" if year == "2023" else "P2-10000", v["成本情景"]]
            require(net == money(q, "净额元") and v["成交"] == q["笔数"], "JOINT_RULE")
        spans.add((year, v["成本情景"], v["规则"]))
    require(len(spans) == 70, "CONTROL_ROWS")
    groups = defaultdict(Counter)
    rules = {}
    for v in rows("medium-rules"):
        net = money(v, "净额元")
        require(
            sum(cents(v[f"{y}净额元"]) for y in range(2021, 2027)) == net
            and money(v, "手续费元", "滑点元") + net == money(v, "毛额元"),
            "EARLIER_CASH",
        )
        tag = v["代码"], v["初始保护"], v["规则标识"]
        tier = v["预算元"]
        rules[tag, tier] = v
        require(
            int(v["候选"])
            == sum(int(v[k]) for k in ("持仓冲突", "风险预算拦截", "保证金拦截", "价带拦截", "无开盘", "成交")),
            "EARLIER_SIGNALS",
        )
        for p in (v["代码"], "all"):
            group = groups[p, v["初始保护"], tier]
            group["策略数"] += 1
            for key in list(v)[7:28]:
                group[key] += int(v[key])
    require(len(rules) == 1200, "EARLIER_ROWS")
    for (code, _), v in rules.items():
        low = rules[code, "1000"]
        require(
            money(v, "净额变化元")
            == money(v, "净额元") - money(low, "净额元")
            == money(v, "新增成交净额元") - money(v, "挤掉成交净额元"),
            "EARLIER_DELTA",
        )
        require(money(v, "加压变化元") == money(v, "加压净额元") - money(low, "加压净额元"), "EARLIER_STRESS")
    keys = set()
    for v in rows("medium-tiers"):
        tag = v["代码"], v["初始保护"], v["预算元"]
        group = groups[tag]
        require(len(group) == 22 and all(int(v[k]) == value for k, value in group.items()), "EARLIER_TOTAL")
        keys.add(tag)
    require(len(keys) == len(groups) == 132, "EARLIER_TIERS")
    print("EXTRA TABLES OK", len(legs), len(spans), len(rules), len(groups))


def main():
    counts = read(HERE / "exports.json")
    for name, n in counts.items():
        require(sum(1 for r in rows(name)) == n, "TABLE_COUNT_" + name)
    require(counts["coverage"] == len(PRODUCTS) and counts["rules"] == 12 and counts["rolls"] == 275, "RESEARCH_SCOPE")
    require(counts["budgets"] == len(TIERS) * len(PRODUCTS) * 4 and counts["walk"] == 40, "BUDGET_TABLE")
    require(counts["cases"] == 8030 and counts["summary"] == 730, "REGISTERED_SAMPLE")
    summary = {key(r): r for r in rows("summary")}
    require(len(summary) == 730, "ACCOUNT_IDS")
    trades = check_trades(summary)
    check_tiers()
    totals = Counter()
    for r in rows("annual"):
        require(money(r, "上半年元", "下半年元") == money(r, "全年元"), "HALVES")
        totals[key(r)] += money(r, "全年元")
    require(all(totals[k] == money(r, "净额元") for k, r in summary.items()), "PERIODS")
    curves = Counter()
    for r in rows("cases"):
        require(money(r, "净额元", "手续费元", "滑点元", "薄量扣减元") == money(r, "毛额元"), "GROSS")
        curves[key(r)] += 1
        if r["情景"] in ("基础成本", "费用滑点加压"):
            which = "净额元" if r["情景"] == "基础成本" else "加压净额元"
            require(money(r, "净额元") == money(summary[key(r)], which), "COST_SCENARIO")
    require(all(curves[k] == 11 for k in summary), "SCENARIOS")

    for p in PRODUCTS:
        result = read(HERE / "products" / (p + "-result.json"))
        require(
            not result["promotion_eligible"] and len(result["results"]) == 73 and result["scope"][1] == DAYS[-1],
            "PUBLIC_RESULT",
        )
        for tag, r in result["results"].items():
            require(r["base"]["net"] == money(summary[p, tag], "净额元"), "RESULT_CASH")
            require(r["gate"]["strong"] == bool(int(summary[p, tag]["扩展校正"])), "SCREEN")
    require(sum(1 for r in rows("windows")) == 1460, "WINDOWS")
    verify_extras()
    print("PUBLIC TABLES OK", len(counts), "tables", trades, "base trades")


if __name__ == "__main__":
    main()
