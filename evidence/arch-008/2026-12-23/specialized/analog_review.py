"""Score the already fixed market-specific weekly analogues against an equal-information risk baseline."""

from __future__ import annotations
import argparse
from collections import Counter
from market_scope import HERE, PRODUCTS, NAMES, read, publish, require, src
from analog_lock import DEST as SCHEDULE
from cashbook import operate, CASES, TRACK
from conditional import replace_series, ALIAS
from specialized_eval import archive_series
from specialized_tables import money, save_table, NAMES_CASE
from retry_analysis import columns, describe
from subbar_compare import revised
from swing_statistics import screening

STYLES = {"selected": "相似周筛选", "reference": "同覆盖最小风险"}


def calendar(history, p):
    forecasts = history["choices"]
    rows = []
    totals = {}
    for name in STYLES:
        totals[name] = Counter(v["week"] for v in forecasts.values() if v[name])
    for start, cutoff in history["cutoffs"].items():
        require(cutoff["through"] < start, "CALENDAR_LOOKAHEAD")
        rows.append(
            [NAMES[p], p, start, cutoff["through"], cutoff["examples"], *[totals[name][start] for name in STYLES]]
        )
    require(sum(r[-1] for r in rows) == sum(totals["reference"].values()), "WEEKLY_FORECASTS")
    return rows


def assess(raw, finer, history, p):
    results = {}
    for name in STYLES:
        choices = {d: r[name] for d, r in history["choices"].items()}
        markets = {}
        for clock, candidate, variants in (("15m", raw, CASES), ("5m", finer, TRACK)):
            if candidate is None:
                continue
            series = replace_series(candidate, p, choices)
            require([r["day"] for r in series] == sorted(choices), "ANALOG_COVERAGE")
            markets[clock] = {c: operate(series, p, ALIAS, case=c).metric for c in variants}
        primary = markets["15m"]
        screen = screening(primary, "budget", "walk", [])
        issues = [v for v in screen["failed"] if v not in ("blocks", "family", "simultaneous")]
        if any(item["incomplete"] for paths in markets.values() for item in paths.values()):
            issues.append("incomplete")
        results[name] = dict(choices=sum(bool(v) for v in choices.values()), by_clock=markets, failed=issues)
    return results


def run(check=False):
    data, _ = archive_series()
    finer = revised(data, read(HERE / "subbar-edits.json.gz"))
    locks = read(SCHEDULE)
    results = {}
    weeks = []
    main = []
    table = []
    pace = src.Pacer()
    for p in PRODUCTS:
        weeks.extend(calendar(locks[p], p))
        results[p] = assess(data, finer, locks[p], p)
        for k, title in STYLES.items():
            record = results[p][k]
            tags = [NAMES[p], p, title, record["choices"]]
            observations = record["by_clock"]
            for clock, variants in observations.items():
                for case, metrics in variants.items():
                    if case == "thin":
                        require(
                            metrics["net"] == metrics["gross"] - metrics["fee"] - metrics["slip"] - metrics["penalty"],
                            "PENALTY",
                        )
                    table.append(
                        [
                            *tags,
                            clock,
                            NAMES_CASE[case],
                            metrics["trades"],
                            *[money(metrics[v]) for v in ("gross", "fee", "slip", "penalty", "net", "dd")],
                            metrics["breach"],
                            metrics["incomplete"],
                        ]
                    )
            first = observations["15m"]
            small = observations["5m"]
            main.append(
                [
                    *tags,
                    *describe(first["base"]),
                    *[money(first[v]["net"]) for v in TRACK[1:]],
                    *[money(small[v]["net"]) for v in TRACK],
                    "、".join(record["failed"]),
                ]
            )
        pace.pace()
    publish(HERE / "analog-results.json.gz", results, check)
    tags = "品种 代码 选择方法 拟开仓天数".split()
    save_table(
        "analog.csv",
        tags
        + columns(2023)
        + "加压元 延迟元 延迟并加压元 五分钟元 五分钟加压元 五分钟延迟元 五分钟延迟并加压元 四年初筛未通过项".split(),
        main,
        check,
    )
    save_table(
        "analog-cases.csv",
        tags + "执行周期 情景 笔数 毛额元 手续费元 滑点元 额外扣减元 净额元 日末最大回撤元 超限次数 未完成".split(),
        table,
        check,
    )
    save_table(
        "analog-weeks.csv",
        "品种 代码 本周首个交易日 训练截止日 此前可用信号数 相似周拟开仓天数 对照拟开仓天数".split(),
        weeks,
        check,
    )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
