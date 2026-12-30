"""Reconcile the two one-leg controls and the fixed and permuted direction diagnostics. Offline only."""

from __future__ import annotations

import argparse
from collections import Counter

from spread_source import HERE, DAYS, prior, read, publish, require, src
from spread_account import Panel, calendar, operate, metrics
from spread_collect import assemble
from spread_audit import check_result, VARIANTS
from spread_control_source import GROUP, HOG, TESTS, bounds, OUTPUT as SOURCE
from spread_direction import LIMIT, POST, orientation
from spread_eval import validate_book, OUTPUT
from spread_signals import CASES
from spread_labels import amount, CASELABEL
from spread_stability import file_buffer

NAMES = {
    "P2": "比价信号·双腿",
    "ratio": "比价信号·仅生猪",
    "price": "生猪自身突破·仅生猪",
    "short": "同触发日·固定空生猪多玉米",
    "long": "同触发日·固定多生猪空玉米",
}
HEAD = (
    "规则 起始日 截至日 成本情景 候选 资金前持仓拦截 预算拦截 保证金拦截 超价带 空时段 成交 空生猪 多生猪 "
    "毛额元 手续费元 滑点元 流动性扣减元 净额元 收益率% 日末最大回撤元 最大回撤% 胜率% 盈利因子 去三大盈利元 "
    "最差笔元 实际损失超限 盘中不利估计超限 追保风险 换月退出 未能定价 "
    "2021净额元 2022净额元 2023净额元 2024净额元 2025净额元 2026净额元"
)


def format_metrics(name, case, m):
    items = [NAMES[name], m["first"], m["last"], CASELABEL[case], m["signals"], m["held"]]
    items += [m["stages"].get(k, 0) for k in ("budget", "capital", "band", "empty")]
    require(sum(items[5:]) + m["trades"] == m["signals"], "CENSUS")
    items += [m["trades"], m["trades"] - m["long"], m["long"]]
    items += [amount(m[k]) for k in ("gross", "fee", "slip", "penalty", "net")]
    items += [m["pct"], amount(m["dd"]), m["dd_pct"], m["winrate"], m["factor"], amount(m["ex3"]), amount(m["worst"])]
    items += [m["breach"], m["intraday_over"], m["margin_call"], m["exits"].get("roll", 0), int(m["incomplete"])]
    items += [amount(m["annual"].get(str(y))) for y in range(2021, 2027)]
    require(len(items) == len(HEAD.split()), "CONTROL_COLUMNS")
    return items


def source_panel(base, data, coverage):
    require(len(data) == 12, "CONTROL_READS")
    totals = Counter()
    session = {p: Counter() for p in GROUP}
    rows = []
    for n, q in enumerate(data):
        i, j, _, _ = bounds(n)
        require(
            (q["index"], q["first"], q["last"], len(q["rows"])) == (n, DAYS[i], DAYS[j - 1], j - i), "CONTROL_WINDOW"
        )
        for p in GROUP:
            session[p].update(q["coverage"][p])
        counter = Counter()
        for ix, slots in enumerate(q["rows"], start=i):
            reference = base.tables["P2"][ix]
            require((slots is None) == (reference is None), "ELIGIBILITY")
            if slots is None:
                continue
            counter["available"] += 1
            require(set(slots) <= set(TESTS) and bool(reference) == ("ratio" in slots), "RATIO_TRIGGER")
            if reference:
                counter["paired"] += 1
                require(slots["ratio"]["side"] == reference["side"], "SAME_SIGNAL")
            if len(slots) == 2:
                require(prior.encode(slots["ratio"]) == prior.encode(slots["price"]), "MATCHED_SINGLE_LEG")
            for tag, e in slots.items():
                require(e["side"] in (-1, 1) and e["risk"] > 0 and e["reserve"] > 0, "PLAN")
                require(e["products"] == [HOG] and e["months"] == [prior.lots(HOG, DAYS[ix])[0]], "MONTH")
                counter[tag] += 1
                require(set(e["paths"]) == set(VARIANTS), "ALL_EXITS")
                for kind, leg in e["paths"].items():
                    age = {"shorter": 6, "longer": 10}.get(kind, 8)
                    status = check_result(leg, kind, ix, age, e["products"], e["months"])
                    require(status != "unresolved", "UNRESOLVED_CONTROL")
                    totals["paths"] += 1
        require(counter == q["counts"], "COUNTS")
        rows.extend(q["rows"])
        totals.update(counter)
    require(len(rows) == len(DAYS) and totals["paired"] == coverage[HOG]["P2"], "ARCHIVE_SPAN")
    for p in GROUP:
        for field in ("main_days", "main_bars", "main_5m", "main_empty", "main_empty_5m"):
            require(coverage[p].get(field, 0) == session[p][field], "PRIMARY_COVERAGE")
    panel = Panel(DAYS, {k: tuple(r.get(k, False) if r is not None else None for r in rows) for k in TESTS})
    return panel, dict(totals=totals, coverage=session)


def evaluate(panel, key, year, case):
    if year == 2021:
        a = operate(panel, case, key, LIMIT)
    else:
        require(year == POST[0], "CUTOFF")
        a = operate(panel, case, policy={y: (key, LIMIT) for y in POST})
    validate_book(a, case)
    require(not a.incomplete and a.days[0].startswith(str(year)), "COVERAGE")
    return metrics(a)


def run(check=False):
    base = calendar(assemble(True), HOG)
    data = read(SOURCE)
    tests, audit = source_panel(base, data["data"], read(HERE / "collection.json")["coverage"])
    original = read(OUTPUT)["products"][HOG]
    require(all(row["pick"] == "P2-10000" for row in original["choices"].values()), "HOG_PLAN")
    pace = src.Pacer()
    buffer, csv = file_buffer(HEAD)
    scenarios = {}
    for year, reference in ((2021, "P2-10000"), (2023, "walk")):
        tests_for_year = {}
        for key in ("P2", *TESTS):
            table = base if key == "P2" else tests
            lines = {c: evaluate(table, key, year, c) for c in CASES}
            if key == "P2":
                require(lines == original["scores"][reference]["metrics"], "BASELINE")
            for c, m in lines.items():
                csv.writerow(format_metrics(key, c, m))
            tests_for_year[key] = lines
            pace.pace()
        scenarios[str(year)] = tests_for_year
    future = orientation(base, scenarios["2023"]["P2"], pace)
    for case, result in future["scenarios"].items():
        require(result["above"] + result["below"] + result["equal"] == future["draws"], "PERMUTATIONS")
        for key in ("short", "long"):
            csv.writerow(format_metrics(key, case, result[key]))
    output = dict(source=audit, closed=data["closed"], scenarios=scenarios, orientation=future)
    publish(HERE / "control-audit.json", output, check)
    publish(HERE / "control-summary.csv", buffer.getvalue().encode("utf-8-sig"), check)
    print("Control checks", audit["totals"], "permutations", future["draws"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
