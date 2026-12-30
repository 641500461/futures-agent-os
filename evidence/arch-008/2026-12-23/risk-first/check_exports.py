"""Read the exported evidence like a consumer. No source login, credentials or live account required."""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from itertools import groupby

from check_arithmetic import price_rules
from check_signals import validate as check_signals
from riskbase import HERE, NAMES, POOLS, SLOTS, LABELS, read, require
from harvest import code_valid
from sourcecheck import summarize
from study import packed, output, lock, archive
from ledger import CASES
from publish import BOOKS, STEPS, GROUPS, PORT

NAMES_INV = {v: k for k, v in BOOKS.items()}
CASES_INV = {v.title: k for k, v in CASES.items()}
RULES_INV = {v: k for k, v in LABELS.items()}
HORIZONS = {name: key for key, name in GROUPS.items()}
D = Decimal
NIL = D(0)


def table(name, folder=HERE):
    with (folder / (name + ".csv")).open(encoding="utf-8-sig", newline="") as f:
        data = csv.DictReader(f)
        rows = list(data)
        require(data.fieldnames and len(set(data.fieldnames)) == len(data.fieldnames), "BAD_HEADER")
        require(all(None not in t and None not in t.values() for t in rows), "BAD_WIDTH")
        return rows


def as_fen(x):
    v = D(x)
    require(v.is_finite() and v * 100 == int(v * 100), "BAD_AMOUNT")
    return int(v * 100)


def minutes(text):
    h, m = map(int, text.split(":"))
    require(0 <= h < 24 and 0 <= m < 60, "CLOCK")
    return ((h + 3) % 24) * 60 + m


def sem(day):
    return day[:4] + ("H1" if 1 <= int(day[5:7]) <= 6 else "H2")


def key_id(row):
    require(BOOKS[row["代码"]] == row["品种"], "SYMBOL_LABEL")
    return HORIZONS[row["区间"]], row["代码"], CASES_INV[row["情景"]]


def expected_keys():
    return {
        (group, p, k)
        for group in GROUPS
        for p in BOOKS
        if group != "walk" or p != PORT
        for k in CASES
        if group != "walk" or k in {"base", "later", "stress"}
    }


def stage_counts(row):
    c = Counter({k: int(row[v]) for k, v in STEPS.items()})
    require(min(c.values()) >= 0 and c["no_exit"] == 0, "STAGE_INVALID")
    require(c["scheduled"] == c["data"] + c["silent"] + c["raw"], "SIGNAL_BALANCE")
    require(
        c["raw"] == sum(c[x] for x in ("veto", "already", "occupied", "risk", "funds", "reward", "submitted")),
        "GATE_BALANCE",
    )
    require(
        c["submitted"] == sum(c[x] for x in ("expired", "band", "no_print", "gap_before", "filled")), "FILL_BALANCE"
    )
    return c


def check_stages(rows, summaries):
    sections = defaultdict(dict)
    for r in rows:
        key = key_id(r)
        code = r["规则或合并"]
        require(code not in sections[key], "DUPLICATE_STAGES")
        sections[key][code] = stage_counts(r)
    require(set(sections) == set(summaries), "STAGE_KEYSET")
    for key, slots in sections.items():
        total = slots.pop("合并")
        p = key[1]
        require(total["filled"] == int(summaries[key]["笔数"]), "FILL_COUNT")
        require(set(slots) == {LABELS[k] for k in POOLS.get(p, ())}, "MISSING_SLOT")
        if p != PORT:
            require(total == sum(slots.values(), Counter()), "INCOMPLETE_SLOTS")
            if key[0] != "walk":
                require(total["scheduled"] == 3 * int(summaries[key]["交易日"]), "MISSING_TIMES")


def receipts(row):
    day = date.fromisoformat(row["交易日"])
    product = NAMES_INV[row["品种"]]
    code = RULES_INV[row["规则"]]
    require(code in POOLS[product] and code_valid(product, row["合约"], day), "RECEIPT_CONTRACT")
    require(row["方向"] in ("多", "空") and row["信号时刻"] == SLOTS[code], "RECEIPT_SIGNAL")
    signal, enter, exit_ = (minutes(row[x]) for x in ("信号时刻", "入场时刻", "退出时刻"))
    require(enter == signal + 3 and enter <= exit_ <= 1077, "RECEIPT_TIME")
    gross, fee, slip, adjustment, net = (as_fen(row[x + "元"]) for x in ("毛利", "手续费", "滑点", "薄量扣减", "净额"))
    require(gross - fee - slip - adjustment == net and fee >= 0 and slip > 0 and adjustment == 0, "RECEIPT_NET")
    rule, tick = price_rules(product, day.isoformat())
    tick_cash = tick * int(rule["multiplier"])
    require(gross % tick_cash == 0 and slip == tick_cash * (4 if row["情景"] == "成本加压" else 2), "SLIP")
    worst = as_fen(row["最差入场风险元"])
    actual = as_fen(row["实际入场预估风险元"])
    require(0 < actual <= worst <= as_fen(row["单笔上限元"]) <= 100000, "ORDER_RISK")
    stop, target, width = (int(row[x + "跳数"]) for x in ("止损", "目标", "入场半宽"))
    require(0 < 2 * width < stop and stop >= 4 and 0 < target <= stop * 2, "ORDER_LEVELS")
    margin = as_fen(row["保证金预留估算元"])
    require(0 < margin <= min(100000000, as_fen(row["入场前权益元"])), "MARGIN")
    if row["退出原因"] == "目标":
        require(0 < gross and abs(gross - tick_cash * target) <= width * tick_cash, "LIMIT_EXECUTION")
    elif row["退出原因"] == "到时":
        require(1075 <= exit_ <= 1077, "DEADLINE")
    else:
        require(row["退出原因"] == "止损" and gross < 0, "STOP_EXECUTION")
        require(-gross >= (stop - width) * tick_cash, "STOP_SHORTFALL")
        if not int(row["跳空止损"]):
            require(-gross <= (stop + width) * tick_cash and -net <= actual, "NON_GAP_STOP")
    return signal, exit_


def totals(record, trades):
    start, balance = D(record["初始权益元"]), D(record["初始权益元"])
    day_balances = []
    profit = []
    force = 0
    for stamp, block in groupby(trades, key=lambda r: r["交易日"]):
        require(record["开始"] <= stamp <= record["结束"], "OUTSIDE_DATES")
        require(not day_balances or day_balances[-1][0] < stamp, "UNORDERED_TRADES")
        opening = balance
        busy = -1
        taken = set()
        for r in block:
            signal, exit_ = receipts(r)
            require(r["品种"] not in taken and signal > busy, "OVERLAPPING")
            require(record["代码"] == PORT or record["品种"] == r["品种"], "WRONG_INSTRUMENT")
            taken.add(r["品种"])
            busy = exit_
            expected = min(D(1000), balance / D(1000), min(D(10000), opening / D(100)) - max(NIL, opening - balance))
            limit = D(r["单笔上限元"])
            require(limit == (expected * 100 // 1) / 100, "CAPITAL_LIMIT")
            require(D(r["入场前权益元"]) == balance, "WRONG_OPENING_EQUITY")
            step = D(r["净额元"])
            profit.append(step)
            force += int(step < -limit)
            balance += step
            require(D(r["退出后权益元"]) == balance, "WRONG_CLOSING_EQUITY")
        day_balances.append((stamp, balance))
    require(len(profit) == int(record["笔数"]) and force == int(record["单笔超限"]), "LEDGER_COUNTS")
    require(balance == D(record["期末权益元"]) and balance - start == D(record["净额元"]), "LEDGER_CASH")
    peak, dd = start, NIL
    for _, v in day_balances:
        peak = max(peak, v)
        dd = max(dd, peak - v)
    require(dd == D(record["日末最大回撤元"]), "LEDGER_DD")
    wins = sorted((v for v in profit if v > 0), reverse=True)
    require(balance - start - sum(wins[:3]) == D(record["剔除最佳三笔元"]), "REMOVE_TOP")
    for name in ("毛利元", "手续费元", "滑点元", "薄量扣减元", "净额元"):
        require(sum(D(r[name]) for r in trades) == D(record[name]), "COLUMN_CASH")
    if profit:
        require(max(profit) == D(record["最大盈利元"]) and min(profit) == D(record["最差交易元"]), "EXTREMES")
        require(max(D(t["保证金预留估算元"]) for t in trades) == D(record["最大保证金元"]), "MARGIN_PEAK")
        require(abs(100 * D(len(wins)) / len(profit) - D(record["胜率%"])) <= D("0.00005"), "WIN_RATE")
    else:
        require(not any(record[x] for x in ("胜率%", "最大盈利元", "最差交易元", "最大保证金元")), "CASH_RESULTS")
    loss = -sum(x for x in profit if x < 0)
    if loss:
        require(abs(sum(wins, NIL) / loss - D(record["盈利因子"])) <= D("0.000005"), "PROFIT_FACTOR")
    else:
        require(record["盈利因子"] == "", "NO_LOSSES")


def read_trades(rows):
    grouped = defaultdict(list)
    for row in rows:
        s = (row["样本"], row["口径"])
        mapping = {("全期样本", "固定"): "known", ("全期样本", "滚动"): "walk"}
        key = mapping[s], NAMES_INV[row["品种或组合"]], CASES_INV[row["情景"]]
        require(key[-1] in {"base", "stress", "unfiltered"}, "UNEXPECTED_TRIAL")
        grouped[key].append(row)
    return grouped


def check_summary(rows):
    result = {}
    for r in rows:
        key = key_id(r)
        require(key not in result and r["路径状态"] == "完整", "SUMMARY_STATE")
        a, b = D(r["初始权益元"]), D(r["期末权益元"])
        n = D(r["净额元"])
        require(
            b - a == n == D(r["毛利元"]) - D(r["手续费元"]) - D(r["滑点元"]) - D(r["薄量扣减元"]), "MONEY_ACCOUNTING"
        )
        require(abs(n * 100 / a - D(r["净收益率%"])) <= D("0.00000005"), "RETURN")
        require(a == 1000000 or key[0] == "recent", "INITIAL_CAPITAL")
        result[key] = r
    require(set(result) == expected_keys(), "SUMMARY_COVERAGE")
    return result


def check_rows(summaries, trades):
    require(set(trades) <= set(summaries), "STRAY_TRADES")
    count = 0
    for key, r in summaries.items():
        g, p, k = key
        if k not in {"base", "stress", "unfiltered"}:
            continue
        if g == "recent":
            t = trades["known", p, k]
            prefix = sum((D(v["净额元"]) for v in t if v["交易日"] < "2024-01-01"), NIL)
            require(prefix + D(1000000) == D(r["初始权益元"]), "RECENT_START")
            selected = [v for v in t if v["交易日"] >= "2024-01-01"]
        else:
            selected = trades[key]
        totals(r, selected)
        count += 1
    return count


def independent_pass(info):
    q = info["health"]
    cases = info["metrics"]
    b = cases["base"]
    n = q["days"]
    halves = [b["halves"][k] for k in sorted(b["halves"])]
    require(len(halves) >= 2 and set(b["counts"]) == set(b["halves"]), "HALF_DATES")
    check = {
        "full_paths": set(cases) == set(CASES) and all(x["complete"] for x in cases.values()),
        "coverage": n >= 600 and 100 * q["full"] >= 99 * n and 100 * q["prior"] >= 85 * n,
        "sample": b["trades"] >= 45 and min(b["counts"].values()) >= 5,
        "halves": sum(x > 0 for x in halves) * 3 >= 2 * len(halves) and min(halves[-2:]) > 0,
        "balanced": b["ex3"] > 0,
        "risk": b["breach"] == 0,
        "source": b["partial"] == 0,
        "direction": b["net"] > cases["reverse"]["net"],
        "resampling": {x["block"] for x in info["bounds"]} == {10, 20}
        and all(x["draws"] == 20000 and 0 < x["low"] <= x["low95"] for x in info["bounds"]),
    }
    for k in ("base", "double", "stress", "later", "combined", "thin", "loose", "tight", "snapshot"):
        check[k] = cases[k]["net"] > 0
    require(
        set(info["failed"]) == {k for k in check if not check[k]} and info["passed"] == all(check.values()), "SCREEN"
    )
    return all(check.values())


def walk_checks(p, info, rows, book):
    grouped = defaultdict(dict)
    for t in rows:
        if NAMES_INV[t["品种"]] != p:
            continue
        h = t["评估半年"]
        code = RULES_INV[t["规则"]]
        require(code not in grouped[h], "DUPLICATE_TRAIN")
        grouped[h][code] = t
    w = info["walk"]
    b = w["metrics"]["base"]
    halves = sorted(b["halves"])
    require(halves == sorted(grouped) == [r["target"] for r in w["log"]], "SEMESTERS")
    require(halves[0] == "2023H1" and halves[-1] == "2026H2", "WALK_RANGE")

    def serial(x):
        return int(x[:4]) * 2 + int(x[-1])

    assignments = {}
    for line in w["log"]:
        h = line["target"]
        before = line["prior"]
        require([serial(k) for k in before] == list(range(serial(h) - 4, serial(h))), "LOOKAHEAD")
        require(min(line["counts"].values()) >= 90 and sum(line["counts"].values()) >= 400, "TRAIN_COVERAGE")
        require(set(grouped[h]) == set(POOLS[p]), "TRAIN_ARMS")
        chosen = [code for code in POOLS[p] if not line["arms"][code]["failed"]]
        pick = max(chosen, key=lambda code: line["arms"][code]["score"], default=None)
        require(pick == line["choice"], "TRAIN_CHOICE")
        assignments[h] = pick
        for code, row in grouped[h].items():
            require(row["训练起"] == before[0] and row["训练止"] == before[-1], "WINDOW")
            require(
                row["是否选定"] == str(int(code == pick)) and row["当期执行"] == LABELS.get(pick, "持有现金"), "CHOSEN"
            )
            if pick == code:
                require(
                    int(row["实际笔数"]) == b["counts"][h]
                    and as_fen(row["当期主净额元"]) == b["halves"][h]
                    and as_fen(row["当期加压净额元"]) == w["metrics"]["stress"]["halves"][h],
                    "TEST_RECEIPT",
                )
            elif pick is None:
                require(b["counts"][h] == 0 and not b["halves"][h], "NO_PICK")
    for t in book:
        require(assignments[sem(t["交易日"])] == RULES_INV[t["规则"]], "TEST_CHOICE")
    ok = (
        b["trades"] >= 30
        and b["net"] > 0
        and w["metrics"]["stress"]["net"] > 0
        and min(b["halves"][h] for h in halves[-2:]) > 0
        and all(v["complete"] and not v["partial"] and not v["breach"] for v in w["metrics"].values())
    )
    require(ok == w["passed"], "WALK_PASS")
    return ok


def historical_summaries(label, evaluation, roll_rows, component_rows, summaries, trades):
    dataset = packed(archive(label))
    sample = read(lock(label))["sample"]
    changes = []
    seen = 0
    expected = 0
    for p, seq in dataset["series"].items():
        seen += len(seq)
        expected += sum(x[2] for x in seq)
        for a, b in zip(seq, seq[1:]):
            if a[1] != b[1]:
                changes.append([b[0], p, a[1], b[1]])
        calendar = {x[0]: x[1] for x in seq}
        for case in trades.values():
            for receipt in case:
                if receipt["品种"] == NAMES[p]:
                    require(calendar[receipt["交易日"]] == receipt["合约"], "EXECUTED_MONTH")
    require(
        sorted(changes)
        == evaluation["changes"]
        == [
            [s["交易日"], NAMES_INV[s["品种"]], s["旧合约"], s["新合约"]]
            for s in roll_rows
            if s["区间"] == GROUPS[label]
        ],
        "ROLL_RECORD",
    )
    require(seen == sample["days"] and expected == sample["minutes"], "SOURCE_TOTALS")
    components = set()
    for row in component_rows:
        if row["区间"] != GROUPS[label]:
            continue
        p = NAMES_INV[row["品种"]]
        name = RULES_INV[row["独立规则"]]
        k = CASES_INV[row["情景"]]
        item = evaluation["products"][p]["components"][name][k]
        require(
            row["观察时刻"] == SLOTS[name]
            and int(row["笔数"]) == item["trades"]
            and as_fen(row["净额元"]) == item["net"] == item["gross"] - item["fee"] - item["slip"],
            "SLOT_RESULTS",
        )
        components.add((p, name, k))
    require(len(components) == len(dataset["series"]) * 6, "ARM_COUNT")
    for p, prod in evaluation["products"].items():
        for g, v in ((label, "all"), ("recent", "recent"), ("walk", "walk")):
            if v not in prod:
                continue
            for k, stats in prod[v]["metrics"].items():
                row = summaries[g, p, k]
                require(
                    as_fen(row["净额元"]) == stats["net"]
                    and int(row["笔数"]) == stats["trades"]
                    and as_fen(row["日末最大回撤元"]) == stats["dd"],
                    "PUBLIC_AMOUNTS",
                )
    for k, stats in evaluation["joint"].items():
        row = summaries[label, PORT, k]
        require(as_fen(row["净额元"]) == stats["net"] and int(row["笔数"]) == stats["trades"], "SHARED_RECEIPT")


def check_candidates(rows, trades, reasons):
    """Every terminal outcome must reconcile with its own account, including never-submitted rows."""
    terminal = {
        "veto",
        "occupied",
        "already",
        "risk",
        "reward",
        "funds",
        "filled",
        "expired",
        "band",
        "gap_before",
        "no_print",
    }
    phrases = {STEPS[key]: key for key in terminal}
    expected = {}
    for (g, p, k), items in trades.items():
        if g != "known" or k != "base":
            continue
        for t in items:
            ref = (g, p, t["交易日"], t["合约"], t["规则"], t["方向"])
            require(ref not in expected, "REPEATED_TRADE")
            expected[ref] = (t["单笔上限元"], t["净额元"])
    seen = set()
    counts = defaultdict(Counter)
    for row in rows:
        g = HORIZONS[row["样本"]]
        p = row["代码"]
        date_text = row["交易日"]
        rule = RULES_INV[row["规则"]]
        signal = (g, p, date_text, rule)
        require(signal not in seen and g == "known", "DUPLICATED_OPPORTUNITY")
        seen.add(signal)
        require(
            NAMES[p] == row["品种"]
            and code_valid(p, row["合约"], date.fromisoformat(date_text))
            and rule in POOLS[p]
            and SLOTS[rule] == row["观察时刻"],
            "CANDIDATE_CONTRACT",
        )
        risk = as_fen(row["区间最差风险元"])
        target = as_fen(row["区间最差目标净收益元"])
        for title, book in (("共享", PORT), ("独立", p)):
            why = phrases[row[title + "终止原因"]]
            allowed = why not in ("already", "occupied", "veto")
            limit = row[title + "风险上限元"]
            realized = row[title + "成交净额元"]
            require((why != "veto") == bool(int(row["通过状态过滤"])) and bool(limit) == allowed, "CHECK_ORDER")
            if allowed:
                require((risk > as_fen(limit)) == (why == "risk"), "CHECK_CAP")
                if why not in ("risk", "funds"):
                    require((target <= 0) == (why == "reward"), "CHECK_TARGET")
            if why == "filled":
                ref = (g, book, date_text, row["合约"], row["规则"], row["方向"])
                require(expected.pop(ref, None) == (limit, realized), "CHECK_FILL")
            else:
                require(realized == "", "NO_FICTIONAL_PNL")
            counts[g, book][why] += 1
    require(not expected, "UNMATCHED_FILLS")
    for item in reasons:
        g, p, k = key_id(item)
        if g == "known" and k == "base" and item["规则或合并"] == "合并":
            c = counts.pop((g, p), Counter())
            require(all(c[key] == int(item[STEPS[key]]) for key in terminal), "UNBALANCED_REJECTIONS")
    require(not counts, "UNEXPECTED_CANDIDATES")


def cross_check():
    stats = {}
    summary = check_summary(table("summary"))
    reasons = table("reasons")
    check_stages(reasons, summary)
    rows = table("trades")
    trades = read_trades(rows)
    candidates = table("candidates")
    check_candidates(candidates, trades, reasons)
    stats["candidates"] = len(candidates)
    stats.update(summaries=len(summary), reasons=len(reasons), trades=len(rows), reconciled=check_rows(summary, trades))
    known = packed(output("known"))
    rolls, components, walk = table("rolls"), table("components"), table("walk")
    stats.update(rolls=len(rolls), components=len(components), walk=len(walk))
    historical_summaries("known", known, rolls, components, summary, trades)
    stats["known_signals"] = check_signals("known", known)
    sampling = read(HERE / "known.sample.json")
    require(summarize("known", sampling["items"]) == sampling["total"], "CHECK_SOURCE")
    stats["known_examples"] = len(sampling["items"])
    access = read(HERE / "review.json")
    require(
        not access["model_ready"]
        and access["model_calls"] == 0
        and not access["simulation_activations"]
        and access["trading_authority"] is False
        and access["review"] == "INDEPENDENT_REVIEW_PENDING",
        "SCOPE",
    )
    eligible = []
    for p in NAMES:
        product = known["products"][p]
        b = independent_pass(product["all"])
        recent = independent_pass(product["recent"])
        step = walk_checks(p, product, walk, trades["walk", p, "base"])
        ok = b and recent and step
        require(access["products"][p] == dict(all=b, recent=recent, walk=step, new_data_only=ok), "VERDICT")
        if ok:
            eligible.append(p)
    require(access["wait_for_forward"] == eligible, "NOMINEES")
    return stats


if __name__ == "__main__":
    print(json.dumps(cross_check(), sort_keys=True))
