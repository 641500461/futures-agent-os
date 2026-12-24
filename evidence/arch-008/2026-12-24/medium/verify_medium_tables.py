"""Read the user-visible tables independently of strategy logic, funding and export functions."""

from __future__ import annotations

from collections import Counter, defaultdict
import csv
from datetime import date
from decimal import Decimal
import gzip
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAPITAL = 100_000_000


def need(condition, why):
    if not condition:
        raise ValueError(why)


def value(x):
    d = Decimal(x) * 100
    need(d.is_finite() and int(d) == d, "PRECISION")
    return int(d)


def table(k):
    with (HERE / (k + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        load = csv.DictReader(f)
        need(len(load.fieldnames) == len(set(load.fieldnames)), k)
        for r in load:
            need(None not in r and None not in r.values(), "SHAPE")
            yield r


def load(k):
    path = HERE / k
    return json.loads(gzip.decompress(path.read_bytes()) if k.endswith(".gz") else path.read_bytes())


def position(series):
    history = dict()
    top = total = draw = 0
    prev = -1
    for i, v in series:
        need(prev < i < 1446 and v != 0 and isinstance(v, int), "DATES")
        prev = i
        total += v
        top = max(top, total)
        draw = max(draw, top - total)
        history[i] = v
    return history, total, draw


def fee_check(record):
    net = value(record["净额元"])
    fees = value(record["手续费元"])
    slip = value(record["滑点元"])
    penalty = value(record["薄量扣减元"])
    gross = value(record["毛额元"])
    need(gross - fees - slip - penalty == net and min(fees, slip, penalty) >= 0, "AMOUNT")
    need(
        int(record["笔数"])
        == sum(int(record[k]) for k in ("保护退出", "到期退出", "换月退出", "年度收尾", "其他退出")),
        "CLOSE",
    )
    if "2026元" in record:
        need(sum(value(record[str(y) + "元"] or "0") for y in range(2021, 2027)) == net, "ANNUAL_SUM")
    need(abs(float(record["累计收益百分比"]) - 100 * net / CAPITAL) < 1e-6, "RETURN")
    return net


def flow(r):
    def n(k):
        return int(r[k])

    need(n("原始信号") + n("未触发") == n("可判品种日"), "CANDIDATE")
    need(
        n("原始信号")
        == sum(n(k) for k in ("持仓跳过", "预算拦截", "保证金拦截", "同日冲突", "价格越界", "无量", "开仓")),
        "ADMISSION",
    )


def dated_trades(k, rows, m, dates):
    yearly = Counter()
    cash = CAPITAL
    prev = ""
    winners = []
    loss = count = 0
    history = Counter()
    for seq, (r, t) in enumerate(zip(rows, m["orders"], strict=True), 1):
        i, j = t["begin"], t["end"]
        d, e = dates[i], dates[j]
        need(
            seq == int(r["序号"])
            and d == r["入场交易日"]
            and e == r["退出交易日"]
            and prev < d <= e
            and d[:4] == e[:4],
            "TRADE_ORDER",
        )
        prev = e
        need(date.fromisoformat(d).isocalendar()[:2] != date.fromisoformat(dates[i - 1]).isocalendar()[:2], "TIMING")
        need(
            r["信号截止"] == dates[i - 1] + " 15:00" and r["信号截止"] < r["入场北京时间"] <= r["退出北京时间"], "CLOCK"
        )
        cap = min(100000, cash // 1000)
        need(cash == value(r["入场前权益元"]) == t["before"], "BEFORE")
        need(
            0 < value(r["风险估计元"]) == t["risk"] <= cap == value(r["预算元"])
            and 0 < value(r["预留开仓资金元"]) <= cash,
            "BUDGET",
        )
        gross = value(r["毛额元"])
        fee = value(r["开仓费元"]) + value(r["平仓费元"])
        slip = value(r["开仓滑点元"]) + value(r["平仓滑点元"])
        net = gross - fee - slip
        need(0 < slip and 0 <= fee and net == value(r["净额元"]) == t["net"] == sum(t["pnl"]), "CHARGES")
        need(int(-net > cap) == int(r["超限"]) and (-net <= cap or r["跳过止损"] == "1"), "OVERRUN")
        for n, v in enumerate(t["pnl"]):
            history[i + n] = v
        need(len(t["pnl"]) - 1 == j - i == int(r["跨日数"]) <= int(r["持仓上限"]), "DURATION")
        cash += net
        need(cash == value(r["退出后权益元"]), "AFTER")
        count += 1
        if net > 0:
            winners.append(net)
        else:
            loss -= net
        yearly[d[:4]] += net
        yearly["n" + d[:4]] += 1
    a = m["metrics"]["base"]
    need(cash - CAPITAL == a["net"] and count == a["trades"] and len(winners) == a["wins"], "HEADLINE")
    need(a["ex3"] == a["net"] - sum(sorted(winners, reverse=True)[:3]), "TOP_THREE")
    need((round(sum(winners) / loss, 6) if loss else None) == a["factor"], "PROFIT_FACTOR")
    for case in ("base", "stress", "delay"):
        values, net, dd = position(m["curves"][case])
        measure = m["metrics"][case]
        need(measure["net"] == net and measure["dd"] == dd, "CURVE")
        if case == "base":
            need({i: v for i, v in history.items() if v} == values, "MARK_TO_MARKET")
    return yearly


def examine_pairs():
    groups = defaultdict(list)
    for r in table("pair-legs"):
        net = value(r["单腿毛额元"]) - value(r["单腿滑点元"]) - value(r["单腿手续费元"])
        need(net == value(r["单腿净额元"]) and value(r["整组风险元"]) <= value(r["整组预算元"]), "PAIRED_LEG")
        groups[r["组合"], r["序号"]].append(r)
    sums = Counter()
    for (key, seq), legs in groups.items():
        need(1 <= len(legs) <= 2 and len({r["方向"] for r in legs}) == len(legs), "COUNT_LEGS")
        total = sum(value(r["单腿净额元"]) for r in legs)
        need(all(value(r["整组净额元"]) == total for r in legs), "EPISODE")
        sums[key] += total
    for r in table("pairs"):
        net = value(r["净额元"])
        need(
            net
            == value(r["多腿贡献元"]) + value(r["空腿贡献元"])
            == value(r["毛额元"]) - sum(value(r[k]) for k in ("手续费元", "滑点元", "薄量扣减元")),
            "PAIR_NET",
        )
        need(
            int(r["组数"]) == int(r["双腿成交"]) + int(r["仅一腿"])
            and int(r["总腿数"]) == 2 * int(r["双腿成交"]) + int(r["仅一腿"]),
            "PAIR_N",
        )
        if r["情景"] == "基础":
            need(sums[r["组合"]] == net, "PAIRED_SUM")
    return len(groups)


def watch():
    outcomes = {}
    counts = Counter()
    moved = Counter()
    for row in table("watch-changes"):
        key = (row["观察策略"], row["成本口径"], row["变化"])
        moved[key] += value(row["净额元"])
        counts[key] += 1
    for row in table("watches"):
        key = (row["观察策略"], row["成本口径"])
        item = key + (row["方案"],)
        outcomes[item] = fee_check(row)
        if row["方案"] == "高波动暂停":
            ref = outcomes[key + ("统一起点",)]
            lost, added = key + ("减少",), key + ("新增",)
            need(
                counts[lost] == int(row["原有成交减少笔数"]) and counts[added] == int(row["腾出新成交笔数"]), "WATCH_N"
            )
            need(outcomes[item] - ref == value(row["同期过滤差额元"]) == moved[added] - moved[lost], "FILTER_CHANGE")
            need(
                value(row["减少的净额元"]) == moved[lost] and value(row["新增净额元"]) == moved[added], "FILTER_RECORD"
            )
    need(len(outcomes) == 24, "WATCH_CASES")


def diagnostic_totals(ledgers):
    keys = {
        "已成交": "trades",
        "持仓中": "held",
        "预算不足": "budget",
        "保证金不足": "capital",
        "开盘越界": "band",
        "无量": "empty",
    }
    total = set()
    for row in table("same-open"):
        ident, status = row["编号"], keys[row["原始状态"]]
        key = (ident, status)
        need(key not in total and not ident.startswith("all/") and not ident.endswith("/annual"), "SINGLE_KEY")
        total.add(key)
        m = ledgers[ident]["metrics"]["base"]
        n = int(row["同开盘可比数"])
        need(n + int(row["其中越界"]) + int(row["其中无量"]) == int(row["次数"]) == m["stages"].get(status, 0), "COUNT")
        if n:
            gross, paid, net = (Decimal(row[k + "均值元"]) for k in ("毛额", "成本", "净额"))
            need(abs(gross - paid - net) <= Decimal("0.00015"), "MEAN_WEDGE")
            if status == "trades":
                need(abs(net * 100 * n - m["net"]) <= Decimal("0.005") * n and n == m["trades"], "MEAN_PNL")
            need(int(row["优于反向笔数"]) + int(row["反向持平笔数"]) <= n, "PAIRED_N")
            need(0 <= int(row["其中相同亏损"]) <= int(row["两边都亏"]) <= n, "PAIRED_LOSSES")
        else:
            need(row["净额均值元"] == row["反向均值元"] == "", "UNMATCHED")
    rows = list(table("switches"))
    need(len(total) == 1200 and len(rows) == 308, "CONTROLS")
    for row in rows:
        n = int(row["相同笔数"])
        need(
            n + int(row["去除笔数"]) == int(row["原笔数"]) and n + int(row["新增笔数"]) == int(row["新笔数"]),
            "SWITCH_N",
        )
        old, new, delta = (value(row[k + "元"]) for k in ("原净额", "新净额", "净变化"))
        common = value(row["相同净额元"])
        need(old == common + value(row["去除净额元"]) and new == common + value(row["新增净额元"]), "SWITCH_CASH")
        need(
            new - old == delta == value(row["新毛额元"]) - value(row["原毛额元"]) + value(row["节省成本元"]),
            "SWITCH_DELTA",
        )
    return len(total) + len(rows)


def pp_accounts(calendar):
    # Separate read-back of entry cutoff, competition for one slot and net cash.
    changed = defaultdict(Counter)
    dates = {s: i for i, s in enumerate(calendar)}

    def label(row):
        return tuple(row[t] for t in ("原账户", "撮合分钟", "情景"))

    n = 0
    for r in table("pp-changes"):
        n += 1
        group = changed[label(r)]
        mult = -1 if r["变化"] == "失去" else 1
        amount = value(r["单笔净额元"])
        need(value(r["对差额贡献元"]) == amount * mult, "CHANGE_SIGN")
        group[r["变化"]] += 1
        group[r["变化"] + "净额"] += amount
        group["净增量"] += mult * amount
    seen = set()
    snapshots = {}
    for r in table("pp-capacity"):
        n += 1
        key = label(r)
        group = changed[key]
        need(
            key not in seen and group["净增量"] == value(r["净增量元"]) == value(r["新净额元"]) - value(r["原净额元"]),
            "FULL_COST",
        )
        seen.add(key)
        need(sum(value(r[str(y) + "元"]) for y in range(2021, 2027)) == group["净增量"], "DATED_CHANGE")
        for mod, prefix in [("加入", "新周边沿"), ("恢复", "恢复原"), ("失去", "失去原")]:
            need(
                group[mod] == int(r[prefix + "笔数"]) and group[mod + "净额"] == value(r[prefix + "净额元"]),
                "DISPLACED",
            )
        if key[0] == "仅原聚丙烯":
            snapshots[key[2]] = value(r["新净额元"])
    need(len(seen) == 8 and set(changed) == seen, "CAPACITY_ROWS")
    tx = defaultdict(list)
    for row in table("pp-ledger"):
        tx[row["情景"]].append(row)
        n += 1
    monthly = defaultdict(dict)
    for r in table("pp-months"):
        n += 1
        months = monthly[r["情景"]]
        k = r["月份"]
        need(k not in months and (not months or k > max(months)), "PP_MONTH")
        months[k] = value(r["净额元"])
        if len(months) >= 12:
            need(sum(list(months.values())[-12:]) == value(r["最近十二月元"]), "ROLL_SUM")
        else:
            need(r["最近十二月元"] == "", "NO_FUTURE")
    per_case = {}
    for r in table("pp-review"):
        n += 1
        case = r["情景"]
        need(case not in per_case and len(monthly[case]) == 72, "PP_SHAPE")
        total = per_case[case] = value(r["净额元"])
        if case in snapshots:
            need(total == snapshots[case], "COMPARE_PP")
        last = -1
        cash = CAPITAL
        cashes = []
        group = Counter()
        for row in tx[case]:
            begin, end = dates[row["入场交易日"]], dates[row["退出交易日"]]
            day = row["决策数据截至"]
            need(0 < begin <= end < 1446 and last < begin and day == calendar[begin - 1], "NO_OVERLAP")
            need(day + " 15:00" < row["入场时段"] <= row["退出时段"] <= calendar[end] + " 15:00", "PP_TIMESTAMP")
            need(
                value(row["资金起点元"]) == cash
                and value(row["风险估计元"]) <= value(row["预算元"]) == min(100000, cash // 1000),
                "PP_CAP",
            )
            v = value(row["净额元"])
            for key in ("毛额元", "手续费元", "滑点元", "薄量扣减元"):
                group[key] += value(row[key])
            need(
                v == value(row["毛额元"]) - sum(value(row[t]) for t in ("手续费元", "滑点元", "薄量扣减元")), "PP_FEES"
            )
            cashes.append(v)
            cash += v
            need(cash == value(row["平仓后权益元"]), "PP_CASH")
            group[row["规则"]] += 1
            group["超限"] += int(-v > value(row["预算元"]))
            last = end
        need(cash - CAPITAL == total == sum(monthly[case].values()), "PP_MONEY")
        need(len(tx[case]) == int(r["合计笔数"]) and group["超限"] == int(r["亏损超限"]), "TRADES")
        for k in ("毛额元", "手续费元", "滑点元", "薄量扣减元"):
            need(group[k] == value(r[k]), "PP_ACCOUNTING")
        need(group["聚丙烯原回摆"] == int(r["原规则笔数"]) and group["聚丙烯周边沿"] == int(r["周边沿笔数"]), "PP_IDS")
        need(total - sum(sorted((v for v in cashes if v > 0), reverse=True)[:3]) == value(r["去三笔元"]), "TRIMMED")
        q = Counter()
        y = Counter()
        for month, amt in monthly[case].items():
            y[month[:4]] += amt
            q[month[:4], (int(month[-2:]) - 1) // 3] += amt
        need(
            total - sum(sorted((v for v in q.values() if v > 0), reverse=True)[:3]) == value(r["去三季元"]),
            "TRIMMED_SEASONS",
        )
        need(
            all(y[k] == value(r[k + "元"]) for k in y) and total - max(y.values()) == value(r["去最佳年元"]), "PP_YEARS"
        )
        series = list(monthly[case].values())
        need(min(sum(series[j : j + 12]) for j in range(len(series) - 11)) == value(r["最弱十二个月元"]), "PP_MIN")
    need(len(per_case) == 10 and set(per_case) == set(monthly) == set(tx), "PP_TOTAL")
    data = load("pp-review.json.gz")
    for key, case in (("base", "基础"), ("delay", "延迟十五分钟"), ("stress", "费用和滑点加压")):
        path, net, dd = position(data["view"]["series"][key])
        need(net == per_case[case] and dd == data["metrics"][key]["dd"], "PP_MARKS")
        months = Counter()
        for ix, t in path.items():
            months[calendar[ix][:7]] += t
        need(months == Counter(monthly[case]), "PP_SETTLE")
    for r in table("pp-timing"):
        n += 1
        need(sum(value(r[str(y) + "元"]) for y in range(2021, 2027)) == value(r["净额元"]), "TIMING_YEAR")
    return n


def paired_readback(trades):
    original = {
        (k, t["入场北京时间"]): t
        for k, tx in trades.items()
        if k.endswith("/hour") and not k.startswith("all/")
        for t in tx
    }
    observed = list(table("protection-entries"))
    for r in observed:
        t = original.pop((r["编号"], r["入场K线"]))
        need(
            r["合约"] == t["合约"] and r["方向"] == t["方向"] and value(r["小时正向元"]) == value(t["净额元"]),
            "OPEN_MATCH",
        )
        need(
            value(r["小时风险元"]) == value(t["风险估计元"]) <= value(r["单笔预算元"]) == value(t["预算元"]),
            "MATCH_CAP",
        )
        need((value(r["日线风险元"]) <= value(r["单笔预算元"])) == bool(int(r["两套均可用"])), "ALTERNATIVE_CHECK")
        r["品种"] = t["品种"]
    need(not original, "UNCHECKED")
    summary = list(table("protection"))
    for row in summary:
        pos = "小时" if row["初始保护"] == "前一小时" else "日线"
        cutoff = {"日波幅也可用": "1", "日波幅未获准": "0", "全部": None}[row["分组"]]
        items = [
            r
            for r in observed
            if row["品种"] in ("全部单品种", r["品种"]) and (cutoff is None or cutoff == r["两套均可用"])
        ]
        vals = [(value(r[pos + "正向元"]), value(r[pos + "反向元"])) for r in items]
        need(
            len(vals) == int(row["笔次"]) and sum(max(a, b) < 0 for a, b in vals) == int(row["两边都亏"]), "PAIRED_LOSS"
        )
        for k in ("正向", "反向", "加压正向", "加压反向"):
            if not items:
                continue
            key = pos + k.replace("加压", "") + ("加压" if k.startswith("加压") else "") + "元"
            need(
                abs(sum(value(r[key]) for r in items) - Decimal(row[k + "均值元"]) * 100 * len(items))
                <= Decimal("0.005") * len(items),
                "SIDE_CASH",
            )
    need(len(summary) == 66, "PAIR_TABLE")
    return len(observed) + len(summary)


def aggregate_readback(trades):
    from statistics import median

    books = {r["编号"]: r for r in table("summary")}

    def inclusion(r, s):
        if s == "逐年选择":
            return r["编号"].endswith("/annual")
        if r["编号"].endswith("/annual"):
            return False
        if s == "共用资金":
            return r["代码"] == "all"
        if s == "全部正式":
            return True
        if r["代码"] == "all":
            return False
        if s.startswith("全部单品种 · "):
            return r["保护依据"] == s.split(" · ")[-1]
        return s in ("全部单品种", r["品种"], "品种专属" if r["规则"] == "specific" else r["名称"])

    def items(scope, protect="全部"):
        return [r for r in books.values() if inclusion(r, scope) and protect in ("全部", r["保护依据"])]

    groups = list(table("groups"))
    for row in groups:
        selected = items(row["范围"], row["保护"])
        tx = [t for r in selected for t in trades[r["编号"]]]
        need(selected and int(row["账户"]) == len(selected) and len(tx) == int(row["成交笔次"]), "GROUP")
        need(sum(int(t["跨日数"]) > 0 for t in tx) == int(row["跨日笔次"]), "GROUP_DAY")
        over = [t for t in tx if int(t["超限"])]
        need(len(over) == int(row["超限笔次"]) and all(int(t["跳过止损"]) for t in over), "OVERRUN")
        events = {(t["交易品种"], t["入场北京时间"], t["方向"], t["退出北京时间"], t["净额元"]) for t in over}
        need(len(events) == int(row["超限独立记录"]), "DUPLICATE_RISK")
        for k, t in (
            ("正毛额", "毛额元"),
            ("正净额", "净额元"),
            ("加压正", "加压元"),
            ("去三正", "去前三笔元"),
            ("加压去三正", "加压去前三笔元"),
            ("去最佳年正", "去最佳年元"),
        ):
            need(int(row[k]) == sum(value(v[t]) > 0 for v in selected), "AGGREGATE_" + k)
        need(
            sum(value(v["毛额元"]) > value(v["手续费元"]) for v in selected) == int(row["扣手续费后仍正"]), "AFTER_FEE"
        )
    available = list(table("opportunities"))
    signals = {r["编号"]: r for r in table("signals")}
    for row in available:
        selected = items(row["品种"], row["保护"])
        tx = [t for r in selected for t in trades[r["编号"]]]
        opening = {(t["合约"], t["入场北京时间"]) for t in tx}
        need(len(opening) == int(row["成交开盘数"]) and len(tx) == int(row["成交笔次"]), "OPENINGS")
        for name, source in (
            ("预算不足", "预算拦截"),
            ("持仓跳过", "持仓跳过"),
            ("原始候选", "原始信号"),
            ("越界", "价格越界"),
        ):
            need(sum(int(signals[t["编号"]][source]) for t in selected) == int(row[name]), "OPPORTUNITY")
    changes = list(table("duration-change"))
    d = defaultdict(Counter)
    for r in changes:
        delta = value(r["中期净额元"]) - value(r["8日净额元"])
        clock = r["中期退出K线"] != r["8日退出K线"]
        need(
            value(r["增量元"]) == delta and int(r["K线变动"]) == int(clock) and int(r["净额变动"]) == int(delta != 0),
            "CHANGE",
        )
        need((clock or delta != 0) and r["中期退出K线"] >= r["8日退出K线"] >= r["入场K线"], "TIMESTAMP")
        d[r["编号"]].update(
            {
                "退出K线改变": int(clock),
                "退出净额改变": int(delta != 0),
                "同K线异净额": int(not clock),
                "异K线同净额": int(delta == 0),
                "延长后改善": int(delta > 0),
                "延长后变差": int(delta < 0),
                "delta": delta,
            }
        )
    for r in table("holding"):
        z = d[r["编号"]]
        need(
            z["delta"] == value(r["中期增量元"])
            and int(r["主方案笔数"]) - int(r["同入场退出K线相同"]) == z["退出K线改变"],
            "DURATION",
        )
    choices = list(table("frequency"))
    records = [r for r in table("turnover") if r["判断方案"] == "原持有期" and int(r["周笔数"]) + int(r["日笔数"])]
    for r in choices:
        pool = [v for v in records if inclusion(books[v["编号"]], r["账户"])]
        need(len(pool) == int(r["可比较"]), "CLOCK")
        for field in ("退出K线改变", "退出净额改变", "同K线异净额", "异K线同净额", "延长后改善", "延长后变差"):
            need(sum(d[v["编号"]][field] for v in pool) == int(r[field]), "DURATION_N")
        for a, b in (("日判断成交", "日笔数"), ("周判断成交", "周笔数")):
            need(sum(int(v[b]) for v in pool) == int(r[a]), "FREQUENCY")
        for a, b in (
            ("日判断正", "日净额元"),
            ("周判断正", "周净额元"),
            ("日判断加压正", "日加压元"),
            ("周判断加压正", "周加压元"),
        ):
            need(sum(value(v[b]) > 0 for v in pool) == int(r[a]), "CLOCK_NET")
        for a, b in (("节省成本中位数元", "节省成本元"), ("净额差中位数元", "净额差元")):
            if pool:
                need(Decimal(r[a]) * 100 == median(Decimal(value(v[b])) for v in pool), "TYPICAL")
            else:
                need(r[a] == "", "NOT_OBSERVED")
    need((len(groups), len(available), len(choices)) == (67, 20, 24), "SUMMARIES")
    return len(groups) + len(available) + len(choices) + len(changes)


def checks():
    sizes = load("exports.json")
    for k, v in sizes.items():
        need(sum(1 for _ in table(k)) == v, "CSV_COUNT_" + k)
    dates = []
    for y in range(2021, 2027):
        dates.extend(r[0] for r in load(f"receipts/{y}.json.gz")["series"]["DCE.pp"])
    need(dates == sorted(set(dates)) and len(dates) == 1446, "CALENDAR")
    evaluation = load("evaluation.json.gz")
    ledgers = {**evaluation["primary"], **{k + "/annual": a for k, a in evaluation["annual"].items()}}
    trades = defaultdict(list)
    for row in table("trades"):
        trades[row["编号"]].append(row)
    need(trades.keys() <= ledgers.keys(), "UNASSIGNED")
    annual = {k: dated_trades(k, trades[k], m, dates) for k, m in ledgers.items()}
    remaining = set(ledgers)
    for row in table("summary"):
        k = row["编号"]
        m = ledgers[k]["metrics"]
        a = m["base"]
        need(fee_check(row) == a["net"] and value(row["日末最大回撤元"]) == a["dd"], "SUMMARY")
        need(
            value(row["加压元"]) == m["stress"]["net"] and value(row["加压去前三笔元"]) == m["stress"]["ex3"], "STRESS"
        )
        need(
            int(row["笔数"]) == a["trades"] and value(row["至2025年末元"]) == a["net"] - a["annual"]["2026"], "EXPOSURE"
        )
        remaining.remove(k)
    need(not remaining, "MISSING_ACCOUNT")
    for row in table("signals"):
        flow(row)
        need(int(row["开仓"]) == len(trades[row["编号"]]), "TRADE_COUNT")
    for key in ("cases", "controls", "baseline"):
        for row in table(key):
            fee_check(row)
    totals = Counter()
    for row in table("yearly"):
        k, y = row["编号"], row["年份"]
        net = value(row["净额元"])
        need(net == annual[k][y] and annual[k]["n" + y] == int(row["成交"]), "YEAR_TRADES")
        totals[k] += net
        need(CAPITAL + totals[k] == value(row["年末权益元"]), "CARRY")
        if k.endswith("/annual"):
            need(row["实际选用"] == (ledgers[k]["choices"][y] or "空仓"), "YEAR_CHOICE")
    parts = Counter()
    for row in table("regimes"):
        k = row["编号"]
        net = value(row["净额元"])
        need(value(row["毛额元"]) - value(row["成本元"]) == net, "REGIME")
        parts[k] += net
    need(parts == totals, "REGIME_TOTAL")
    for row in table("holding"):
        need(value(row["同入场净额元"]) - value(row["同入场八日净额元"]) == value(row["中期增量元"]), "HOLD")
        need(sum(int(row[k]) for k in ("改善", "变差", "持平")) == int(row["主方案笔数"]), "HOLD_N")
    for row in table("turnover"):
        need(
            value(row["净额差元"])
            == value(row["周净额元"]) - value(row["日净额元"])
            == value(row["毛额差元"]) + value(row["节省成本元"]),
            "CHANGE",
        )
    for row in table("selection"):
        y = int(row["年份"])
        eligible = row["最弱净额元"] != ""
        need(int(row["训练截至"][:4]) == y - 1 and (not int(row["入选"]) or eligible), "SELECTION")
        if eligible:
            need(value(row["最弱净额元"]) == min(value(row[k]) for k in ("加压元", "延迟元", "去三笔元")) > 0, "PICK")
    coverage = list(table("coverage"))
    need(
        sum(int(r["主力5分钟"]) for r in coverage) == 1046967
        and sum(int(r["换月"]) for r in coverage) == sizes["rolls"] == 275,
        "DATA",
    )
    episodes = examine_pairs()
    watch()
    extra_rows = diagnostic_totals(ledgers) + pp_accounts(dates) + aggregate_readback(trades) + paired_readback(trades)
    print(
        "CSV verified",
        dict(
            books=len(ledgers),
            trades=sum(map(len, trades.values())),
            pairs=episodes,
            rows=sum(sizes.values()) + extra_rows,
        ),
    )


if __name__ == "__main__":
    checks()
