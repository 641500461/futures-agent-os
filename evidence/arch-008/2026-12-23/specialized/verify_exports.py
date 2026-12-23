"""Independent cent-level reconciliation of the review CSVs, reading no executable model or price feed."""

from __future__ import annotations
from collections import Counter, defaultdict
from decimal import Decimal
import csv
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIZES = {
    "coverage": 10,
    "coverage-by-year": 60,
    "products": 10,
    "primary": 70,
    "opportunities": 70,
    "summary": 140,
    "weekly-history": 72,
    "week-replay": 311,
    "scenarios": 1400,
    "five": 700,
    "yearly": 840,
    "annual-choice": 40,
    "attribution": 70,
    "retry-robustness": 280,
    "conditional": 160,
    "reserves": 120,
    "reserve-effect": 2 * 70 * 4,
    "common-capital": 27,
    "direction": 144,
    "analog": 20,
    "analog-cases": 280,
    "analog-weeks": 2040,
    "rolls": 285,
}
COST = ("毛额元", "手续费元", "滑点元", "净额元")


def check(test, code):
    if not test:
        raise ValueError(code)


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        data = csv.DictReader(f)
        check(data.fieldnames and len(set(data.fieldnames)) == len(data.fieldnames), "AMBIGUOUS_" + name)
        items = list(data)
    check(items and all(None not in r and None not in r.values() for r in items), "COLUMNS_" + name)
    if name in SIZES:
        check(len(items) == SIZES[name], "ROW_COUNT_" + name)
    return items


def cents(s):
    v = Decimal(s) * 100
    check(v == int(v), "ROUNDING")
    return int(v)


def cash(record):
    gross, fee, slip, net = (cents(record[k]) for k in COST)
    extra = cents(record.get("额外扣减元", record.get("薄量扣减元", "0")))
    check(min(extra, fee, slip) >= 0 and gross - fee - slip - extra == net, "NET_OF_COST")
    return net


def index(row):
    return row["代码"], row["资金"], row["规则标识"]


def summary(collect):
    groups = defaultdict(list)
    for record in collect["trades"]:
        groups[index(record)].append(record)
    by_year = {}
    for row in collect["yearly"]:
        key = (*index(row), row["年度"])
        check(key not in by_year, "DUPLICATE_YEAR")
        by_year[key] = row
    seen = set()
    budgets = Counter()
    for row in collect["summary"]:
        key = index(row)
        check(key not in seen, "DUPLICATE_POLICY")
        seen.add(key)
        log = groups.pop(key, [])
        check(len(log) == int(row["笔数"]), "EXECUTION_COUNT")
        funds = 100_000_000
        last = ""
        count = Counter()
        pnl = Counter()
        gains = []
        for tr in log:
            d = tr["进场交易日"]
            check("2021-01-04" <= d <= tr["出场交易日"] <= "2026-12-21" and last < d, "OVERLAP")
            check(d[:4] == tr["出场交易日"][:4], "CROSS_YEAR")
            last = tr["出场交易日"]
            net = cash(tr)
            cap = min(100_000, funds // 1000)
            check(cents(tr["之前权益元"]) == funds and cents(tr["单笔预算元"]) == cap, "CASH_AT_ENTRY")
            check(cents(tr["预留资金元"]) <= funds and int(tr["超限"]) == int(-net > cap), "ADMISSION")
            if key[1] == "按预算":
                check(cents(tr["事前风险元"]) <= cap, "OVER_CAP")
                budgets["trades"] += 1
                budgets["overnight"] += int(d < last)
                budgets["breach"] += int(-net > cap)
            other = tr["另一合约"]
            check(bool(other) == (row["类别"] != "方向"), "EXPOSURE")
            check(not other or (other != tr["主合约"] and {tr["方向"], tr["另一方向"]} == {"多", "空"}), "PAIR")
            funds += net
            count[d[:4]] += 1
            pnl[d[:4]] += net
            if net > 0:
                gains.append(net)
        for y in map(str, range(2021, 2027)):
            item = by_year.pop((*key, y))
            check(int(item["笔数"]) == count[y] and cents(item["净额元"]) == pnl[y], "ANNUAL_CASH")
        check(funds - 100_000_000 == cash(row), "ACCOUNT_BALANCE")
        check(cash(row) - sum(sorted(gains, reverse=True)[:3]) == cents(row["去最佳三笔元"]), "DEPENDENCE")
        for label in COST:
            check(sum(cents(v[label]) for v in log) == cents(row[label]), "COST_LINE")
    check(not groups and not by_year, "UNKNOWN_ACCOUNT")
    check(budgets == dict(trades=3826, overnight=2007, breach=47), "CONTROL_COUNT")
    return budgets


def verify():
    more = ("trades", "execution-differences", "overruns", "direction-trades")
    data = {k: rows(k) for k in (*SIZES, *more)}
    # Both account variants occupy the same row. Verify every clock, product, rule and price case.
    pairs = {(r["撮合粒度"], r["代码"], r["标识"], r["情景"]) for r in data["reserve-effect"]}
    check(
        pairs
        == {
            (clock, r["代码"], r["标识"], scenario)
            for r in data["primary"]
            for clock in ("15m", "5m")
            for scenario in ("基础", "费用及滑点加压", "延迟一根", "延迟并加压")
        },
        "RESERVE_COVERAGE",
    )
    for row in data["reserve-effect"]:
        cents(row["原净额元"])
        cents(row["加预留后净额元"])
    for group in (
        "scenarios",
        "common-capital",
        "conditional",
        "retry-robustness",
        "primary",
        "analog-cases",
        "analog",
    ):
        for item in data[group]:
            cash(item)
    for item in data["five"]:
        check(cents(item["5分钟净额元"]) - cents(item["原净额元"]) == cents(item["差异元"]), "CASH_DIFFERENCE")
        check(
            int(item["原笔数"]) - int(item["仅原执行"]) == int(item["复核笔数"]) - int(item["仅5分钟"]),
            "FILL_DIFFERENCE",
        )
    for item in data["coverage"]:
        for tag in ("主力", "远月"):
            check(int(item[tag + "5分"]) == 3 * int(item[tag + "15分"]), "COVERAGE")
    check(all(r["最后训练日"] < r["年份"] for r in data["annual-choice"]), "FUTURE_TRAINING")
    split = data["coverage-by-year"]
    check(Counter(r["年度"] for r in split) == {str(y): 10 for y in range(2021, 2027)}, "ANNUAL_PRODUCTS")
    check(
        [
            sum(int(r[k]) for r in split)
            for k in ("主力天数", "后月缺口", "实际换月次数", "预热天数", "日盘可判断日", "跨期可判断日")
        ]
        == [14455, 12, 275, 620, 13507, 13217],
        "YEAR_ROLLUP",
    )
    check(all(r["训练截止日"] < r["本周首个交易日"] for r in data["analog-weeks"]), "FUTURE_WEEK")
    for row in data["products"]:
        check(
            int(row["空仓时信号"]) == sum(int(row[k]) for k in ("超预算", "价格偏离", "开盘无量", "成交数")), "FUNNEL"
        )
    primary = data["primary"]
    check(
        [sum(cents(r[k]) > 0 for r in primary) for k in ("毛额元", "净额元", "剔除最佳三笔元")] == [28, 11, 0],
        "PROFIT_SURVIVAL",
    )
    check(sum(min(cents(r["净额元"]), cents(r["加压元"])) > 0 for r in primary) == 7, "STRESS_SURVIVAL")
    check(
        [sum(int(r[k]) for r in primary) for k in ("空仓信号", "价格偏离", "预算拦截", "开盘无量", "成交数")]
        == [10801, 4775, 2198, 2, 3826],
        "ENTRY_COUNTS",
    )
    check(Counter(r["代码"] for r in primary) == {r["标识"]: 7 for r in data["products"]}, "MARKET_SCOPE")
    days = 0
    for w in data["week-replay"]:
        days += int(w["本周交易日"])
        check(days == int(w["累计交易日"]) and int(w["账户核对数"]) == 288, "WEEKLY_TOTAL")
    check(days == 1445 and data["week-replay"][-1]["周五"] == "2026-12-18", "HISTORICAL_CUTOFF")
    for name in ("README.md", "METHOD.md", "findings.md"):
        for target in re.findall(r"\]\(([^)]+)\)", (HERE / name).read_text()):
            if target.startswith("https://") or ".runtime/" in target:
                continue
            check((HERE / target.split("#")[0]).exists(), "MISSING_LINK_" + target)
    counts = summary(data)
    sign_counts = Counter()
    sign_pnl = Counter()
    for group in ("direction-trades", "direction"):
        for row in data[group]:
            sig = row["代码"], row["标识"], row["情景"]
            vals = [cents(row[k]) for k in ("同日原方向元", "同日反向元", "固定多首腿元", "固定空首腿元")]
            check(sum(vals[:2]) == sum(vals[2:]), "MATCHED_SUM")
            if group == "direction-trades":
                check(vals[0] == vals[2 if row["原首腿方向"] == "1" else 3], "ORIGINAL_ARM")
                sign_counts[sig] += 1
                sign_pnl[sig] += vals[0]
            else:
                check(sign_counts[sig] == int(row["共同笔数"]) and sign_pnl[sig] == vals[0], "DIRECTION_TOTAL")
    print(json.dumps(dict(tables=len(data), records=sum(map(len, data.values())), funded=counts), sort_keys=True))


if __name__ == "__main__":
    verify()
