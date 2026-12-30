"""Read the user-facing files back, independently of matching and pricing code."""

from __future__ import annotations
from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal
import gzip
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
START = 100_000_000


def valid(expr, why):
    if not expr:
        raise ValueError(why)


def cents(v):
    x = Decimal(v) * 100
    valid(x.is_finite() and int(x) == x, "NOT_FEN")
    return int(x)


def read(name):
    with (HERE / name).open(encoding="utf8") as f:
        return json.load(f)


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        stream = csv.DictReader(f)
        valid(len(set(stream.fieldnames)) == len(stream.fieldnames), "HEADER")
        for x in stream:
            valid(None not in x and None not in x.values(), "CSV_SHAPE")
            yield x


def entries(records):
    latest = ""
    cash = START
    a = Counter()
    wins = []
    for i, r in enumerate(records, 1):
        d, e = r["入场交易日"], r["退出交易日"]
        valid(latest < d <= e and d[:4] == e[:4], "OVERLAP")
        latest = e
        valid(i == int(r["序号"]) and cents(r["入场前权益元"]) == cash, "TRADE_BEFORE")
        cap = min(100_000, cash // 1000)
        valid(0 < cents(r["风险估计元"]) <= cents(r["预算元"]) == cap, "RISK")
        gross = cents(r["毛额元"])
        net = cents(r["净额元"])
        if "滑点元" in r:
            fee, slip = cents(r["手续费元"]), cents(r["滑点元"])
        else:
            fee = cents(r["开仓费元"]) + cents(r["平仓费元"])
            slip = cents(r["入场滑点元"]) + cents(r["退出滑点元"])
            valid(int(r["超限"]) == int(-net > cap) and 0 < cents(r["预留保证金及费用元"]) <= cash, "ADMITTED")
            valid(r["入场北京时间"] > r["信号截止"] and r["退出北京时间"] >= r["入场北京时间"], "ACTION_TIME")
        cash += net
        valid(fee >= 0 and slip > 0 and gross - fee - slip == net and cents(r["退出后权益元"]) == cash, "TRADE_CASH")
        a.update(
            trades=1,
            overnight=int(e > d),
            gross=gross,
            fee=fee,
            slip=slip,
            net=net,
            wins=int(net > 0),
            loss=max(0, -net),
            breach=int(-net > cap),
        )
        a["net" + d[:4]] += net
        a["trades" + d[:4]] += 1
        if net > 0:
            wins.append(net)
    a["ex3"] = a["net"] - sum(sorted(wins, reverse=True)[:3])
    a["factor"] = round(sum(wins) / a["loss"], 6) if a["loss"] else None
    a["winrate"] = round(100 * len(wins) / len(records), 4) if records else None
    return a


def funds(series, size):
    balance = top = dd = 0
    old = -1
    for i, amount in series:
        valid(old < i < size and isinstance(amount, int), "SERIES_ORDER")
        old = i
        balance += amount
        top = max(top, balance)
        dd = max(dd, top - balance)
    return balance, dd


def flow(v):
    valid(
        v["交易日"]
        == sum(
            v[k] for k in ("空仓无信号", "条件不可用", "占仓日", "预算拦截", "保证金不足", "价格越界", "无量", "开仓")
        ),
        "DATES",
    )
    valid(
        v["信号"] == sum(v[k] for k in ("持仓跳过信号", "预算拦截", "保证金不足", "价格越界", "无量", "开仓"))
        and v["持仓跳过信号"] <= v["占仓日"],
        "SIGNAL",
    )
    valid(
        0 <= v["重试成交"] <= min(v["开仓"], v["发起重试"]) and v["发起重试"] <= v["开仓"] + v["价格越界"] + v["无量"],
        "RETRY",
    )


def key(r):
    return r["代码"], r["规则"]


def check_records(diagnostic):
    name = "confirmation" if diagnostic else "summary"
    prefix = "confirmation-" if diagnostic else ""
    source = "confirmation.json.gz" if diagnostic else "results.json.gz"
    with gzip.open(HERE / source, "rt", encoding="utf8") as f:
        data = json.load(f)
    if diagnostic:
        index = {tuple(k.split("/")): v["metrics"] for k, v in data.items()}
        products = {}
    else:
        index = {(p, t): v["metrics"] for p, d in data.items() for t, v in d["records"].items()}
        products = {(p, x["key"]): x for p in data for x in read("products/" + p + "-result.json")["offers"]}
        valid(set(products) == set(index), "PRODUCT_KEYS")
    details = defaultdict(list)
    for r in rows(prefix + "trades"):
        details[key(r)].append(r)
    seen = set()
    charged = 0
    for r in rows(name):
        k = key(r)
        valid(k in index and k not in seen, "DUPLICATE")
        seen.add(k)
        m = index[k]
        a = m["base"]
        stat = entries(details.pop(k, []))
        charged += stat["trades"]
        for field, title in (
            ("gross", "毛额元"),
            ("fee", "手续费元"),
            ("slip", "滑点元"),
            ("net", "净额元"),
            ("ex3", "去前三笔元"),
        ):
            valid(stat[field] == a[field] == cents(r[title]), "SUMMARY_CASH")
        for field, title in (
            ("trades", "笔数"),
            ("overnight_trades", "跨日"),
            ("breach", "超限笔数" if diagnostic else "预算超限数"),
        ):
            valid(
                stat["overnight" if field == "overnight_trades" else field] == a[field] == int(r[title]), "TRADE_COUNT"
            )
        for field, title in (("winrate", "胜率%"), ("factor", "盈利因子")):
            valid(stat[field] == a[field] == (float(r[title]) if r[title] else None), "OUTCOME")
        for yr, net in a["annual"].items():
            valid(stat["net" + yr] == net and stat["trades" + yr] == a["counts"][yr], "YEAR_BALANCE")
        valid(
            cents(r["日末最大回撤元"]) == a["dd"] and float(r["收益率%"]) == round(100 * stat["net"] / START, 6), "NAV"
        )
        for c, title in (
            ("stress", "加压元"),
            ("delay", "延迟元"),
            ("combined", "延迟并加压元"),
            ("reverse", "反向元"),
        ):
            valid(cents(r[title]) == m[c]["net"], "SHOCK")
        if not diagnostic:
            rec = products[k]
            valid(rec["base"] == a, "PRODUCT_TABLE")
            for c, col in (("base", "path"), ("stress", "stressPath")):
                valid(funds(rec[col], rec["days"]) == (m[c]["net"], m[c]["dd"]), "DRAW")
            valid(
                int(r["原始信号"])
                == sum(int(r[q]) for q in ("占仓信号", "预算拦截", "保证金不足", "价格越界", "时段无量", "笔数")),
                "ATTRIBUTION",
            )
    valid(not details and seen == set(index) and len(seen) == (44 if diagnostic else 160), "ALL")
    kinds = dict(
        zip(
            "基础 双倍滑点 费用和滑点加压 晚十五分钟 延迟并加压 提前退出 延后退出 反向 薄量盈利归零".split(),
            "base double stress delay combined shorter longer reverse thin".split(),
            strict=True,
        )
    )
    checked = set()
    for r in rows(prefix + "cases"):
        k = key(r)
        c = kinds[r["情景"]]
        m = index[k][c]
        valid((k, c) not in checked and int(r["笔数"]) == m["trades"] and int(r["超限笔数"]) == m["breach"], "CASE")
        checked.add((k, c))
        for field, title in (
            ("gross", "毛额元"),
            ("fee", "手续费元"),
            ("slip", "滑点元"),
            ("net", "净额元"),
            ("penalty", "薄量扣减元"),
            ("ex3", "去前三笔元"),
            ("dd", "日末最大回撤元"),
        ):
            valid(cents(r[title]) == m[field], "CASE_CASH")
        valid(m["net"] == m["gross"] - m["fee"] - m["slip"] - m["penalty"], "PENALTY")
    valid(len(checked) == 9 * len(seen), "CASE_COUNT")
    return index, charged


def carry_check():
    grouped = defaultdict(list)
    for row in rows("carry-trades"):
        grouped[(*key(row), row["方案"])].append(row)
    amounts = {(r["代码"], r["时段"], r["年"]): r["增量预留元"] for r in rows("carry-rates")}
    valid(len(amounts) == 120, "CARRY_DATES")
    modes = set()
    count = 0
    all_rows = 0
    for r in rows("carry-effect"):
        all_rows += 1
        valid(
            cents(r["净额元"])
            == cents(r["毛额元"]) - cents(r["手续费元"]) - cents(r["滑点元"])
            == sum(cents(r[str(y) + "元"]) for y in range(2023, 2027)),
            "CARRY_TOTAL",
        )
        if r["情景"] != "基础":
            continue
        mode = (*key(r), r["方案"])
        valid(mode not in modes, "CARRY_DUPLICATE")
        modes.add(mode)
        records = grouped.pop(mode, [])
        stats = entries(records)
        count += stats["trades"]
        valid(
            (stats["trades"], stats["overnight"], stats["breach"])
            == (int(r["笔数"]), int(r["跨日笔数"]), int(r["超限笔数"])),
            "CARRY_FILLS",
        )
        for field, title in (
            ("gross", "毛额元"),
            ("fee", "手续费元"),
            ("slip", "滑点元"),
            ("net", "净额元"),
            ("ex3", "去前三笔元"),
        ):
            valid(stats[field] == cents(r[title]), "CARRY_MATCH")
        for order in records:
            risk = cents(order["风险估计元"])
            cap = cents(order["预算元"])
            used = cents(order["实际增量预留元"])
            valid(risk + used <= cap, "CARRY_ADMISSION")
            assigned = amounts[r["代码"], r["时段"], order["入场交易日"][:4]]
            room = assigned != "样本不足" and risk + cents(assigned) <= cap
            if r["方案"] == "原波段":
                valid(used == 0 and order["采用期限"] == "波段", "ORIGINAL_POLICY")
            elif order["采用期限"] == "日内":
                valid(
                    not room
                    and r["时段"] != "尾盘"
                    and used == 0
                    and order["入场交易日"] == order["退出交易日"]
                    and r["方案"] == "不足则日内或放弃",
                    "CARRY_FALLBACK",
                )
            else:
                valid(room and cents(assigned) == used, "CARRY_GUARD")
    valid(not grouped and len(modes) == 180 and all_rows == 720, "CARRY_COVERAGE")
    return count


def friday_totals(records):
    """Rebuild cumulative figures from weekly changes, including any open mark."""
    previous = None
    opened = closed = retried = net = paid = dd = breach = 0
    for record in records:
        day = date.fromisoformat(record["历史周五"])
        valid(day.weekday() == 4 and (previous is None or (day - previous).days == 7), "WEEK_ORDER")
        previous = day
        added, exited, second = (int(record[k]) for k in ("本周开仓", "本周平仓", "本周重试成交"))
        valid(0 <= second <= added and exited >= 0, "WEEK_COUNTS")
        opened += added
        closed += exited
        retried += second
        held = record["周末持仓"]
        valid(opened - closed == int(bool(held)), "WEEK_POSITION")
        net += cents(record["本周净变化元"])
        valid(net == cents(record["累计净额元"]), "WEEK_MOVE")
        realized, mark = cents(record["累计已实现元"]), cents(record["未平仓净浮动元"])
        valid(net == realized + mark and (held or mark == 0), "WEEK_MARK")
        cost, draw, excess = (
            cents(record["累计手续费及滑点元"]),
            cents(record["累计日末最大回撤元"]),
            int(record["累计超限笔数"]),
        )
        valid(cost >= paid and draw >= dd and breach <= excess <= closed, "WEEK_CUMULATIVE")
        paid, dd, breach = cost, draw, excess
    valid(previous is not None, "WEEK_EMPTY")
    return dict(opened=opened, closed=closed, retried=retried, net=net, paid=paid, dd=dd, breach=breach)


def run():
    count = carry_check()
    a, n = check_records(False)
    b, j = check_records(True)
    totals = read("exports.json")["counts"]
    valid(totals["trades"] == n, "ROWS")
    for name, num in totals.items():
        valid(sum(1 for _ in rows(name)) == num, "LENGTH_" + name)
    valid(
        [totals[k] for k in ("summary", "yearly", "cases", "models", "selection", "coverage", "rolls", "comparison")]
        == [160, 840, 1440, 200, 400, 60, 275, 40],
        "COVERAGE",
    )
    total = Counter()
    for line in rows("coverage"):
        total.update({k: int(line[k]) for k in ("交易日", "5分钟根数", "15分钟根数", "换月数")})
    valid(
        tuple(total[k] for k in ("交易日", "5分钟根数", "15分钟根数", "换月数")) == (14455, 1046967, 348989, 275),
        "CLOCK",
    )
    balances = defaultdict(lambda: START)
    choices = {str(y): read(f"choices/{y}.json")["decisions"] for y in range(2023, 2027)}
    for r in rows("yearly"):
        k = key(r)
        y = r["年份"]
        net = cents(r["净额元"])
        balances[k] += net
        valid(
            net == a[k]["base"]["annual"][y] and net == cents(r["毛额元"]) - cents(r["手续费元"]) - cents(r["滑点元"]),
            "YEAR_CASH",
        )
        valid(cents(r["年末权益元"]) == balances[k], "YEAR_EQUITY")
        if r["规则"] == "annual_choice":
            choice = r["实际使用规则"]
            # Prior-year profits affect future risk limits. Selection must match the record, while cash can differ.
            valid(
                choice == (choices[y][k[0]]["choice"]["selected"] or "空仓")
                and (choice != "空仓" or (net == 0 and int(r["成交笔数"]) == 0)),
                "ANNUAL_PICK",
            )
    history = {}
    for r in rows("watch-flow"):
        flow({k: int(r[k]) for k in list(r)[4:]})
        k = r["历史周五"], r["代码"], r["成本"]
        valid(k not in history, "DUPLICATE_WEEK")
        history[k] = r
    valid(len(history) == 1866, "HISTORY")
    books = defaultdict(list)
    for r in rows("watch-history"):
        today = history.pop((r["历史周五"], r["代码"], r["成本"]))
        valid(today["开仓"] == r["本周开仓"] and today["重试成交"] == r["本周重试成交"], "HISTORY_ENTRIES")
        books[r["代码"], r["成本"]].append(r)
    valid(not history and len(books) == 6, "MISSING_WEEK")
    historical = read("watch-history.json")
    valid(historical["scored_forward_days"] == 0, "WEEK_FORWARD")
    for name, series in historical["records"].items():
        for case, title in (("base", "基础"), ("stress", "加压")):
            lines = books.pop((name, title))
            totals = friday_totals(lines)
            ref = series[case]
            expected = ref["latest"]
            valid(len(lines) == ref["weeks"] == 311 and lines[-1]["历史周五"] == ref["last_complete"], "WEEK_RANGE")
            valid(totals.pop("paid") == expected["fee"] + expected["slip"], "WEEK_COST")
            valid(all(expected[k] == v for k, v in totals.items()), "WEEK_TOTAL")
            # The first 2026 trading day was after this weekend. Its week ends with the 2025 cut.
            cutoff = next(r for r in lines if r["历史周五"] == "2026-01-02")
            account = ref["all_through_monday"]
            annual = account["annual"]
            valid(
                sum(annual.values()) == account["net"]
                and not cutoff["周末持仓"]
                and account["net"] - annual["2026"] == cents(cutoff["累计净额元"]),
                "WEEK_PRIOR_YEARS",
            )
    valid(not books, "EXTRA_WEEK")
    print(
        "CSV",
        dict(
            books=len(a) + len(b),
            scenarios=9 * (len(a) + len(b)),
            trades=n,
            diagnostic_trades=j,
            carry_trades=count,
            weekly=1866,
        ),
    )


if __name__ == "__main__":
    run()
