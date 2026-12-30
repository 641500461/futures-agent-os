"""Join the three evidence families by exchange date, market and research stage, never by provider row offset."""

from collections import Counter
import argparse

from swing_base import HERE, PRODUCTS, YEARS, NAMES, dates, read, publish, require
from swing_tape import read_product
from swing_export import csvbytes
from fine_collect import binding
from five_check import SOURCE as FINE, REVIEW
from structure_book import SOURCE as STRUCTURE, OUTCOME
from verify_swing import table


def split_totals(rows):
    counts = Counter()
    for p, d in rows:
        counts[p, d[:4]] += 1
    return counts


def structure_counts(year, p):
    # The producer serializes a Counter. Zero buckets may be absent, e.g. 2021 hogs.
    counts = Counter(year["coverage"][p])
    signals = [v for row in year["receipts"][p] for v in row[3]]
    require(
        len(signals) == counts["setups"]
        and sum(v[3] <= 100000 for v in signals) == counts["within"]
        and all(bool(v[5]) == (v[3] <= 100000) for v in signals),
        "COVERAGE_STRUCT_FILTER",
    )
    return counts


def audit(check=False):
    coverage = read(HERE / "scope.json")
    lower = read(FINE)
    added = read(STRUCTURE)
    require(lower["provenance"] == added["provenance"] == binding(), "COVERAGE_BINDING")
    full = read(REVIEW)["counts"]
    follow = read(OUTCOME)["total"]
    probe = table("proposals")
    fixed = split_totals((t["代码"], t["交易日"]) for t in probe if t["结果"] == "成交")
    blocked = split_totals((t["代码"], t["交易日"]) for t in probe if t["结果"] == "超预算")
    triggers = split_totals((t["代码"], t["交易日"]) for t in probe)
    traded = split_totals((t["代码"], t["开仓交易日"]) for t in table("structure-trades"))
    frame = [
        [
            "年份",
            "品种",
            "代码",
            "交易首日",
            "交易末日",
            "交易日",
            "15分钟根数",
            "5分钟根数",
            "5分钟无量根数",
            "年内交割月数",
            "换月日数",
            "仅预热",
            "可计算首日",
            "可计算日",
            "方向信号",
            "预算拦截",
            "预算内完成交易",
            "复核路径",
            "成交盈亏变化路径",
            "保证金峰值变化路径",
            "追加规则信号",
            "追加信号符合硬上限",
            "追加规则成交",
        ]
    ]
    grouped = {p: read_product(p) for p in PRODUCTS}
    counts = Counter()
    for year in map(str, YEARS):
        for p, series in grouped.items():
            lower_counts = lower["years"][year]["coverage"][p]
            extra = structure_counts(added["years"][year], p)
            idx = [i for i, x in enumerate(series) if x.date[:4] == year]
            rows = [series[i] for i in idx]
            length = sum(dates()[1][p][r.date][1] for r in rows)
            changes = sum(i > 0 and series[i].symbol != series[i - 1].symbol for i in idx)
            votes = sum(len(r.side) for r in rows)
            ready = [r.date for r in rows if r.ready]
            warm = sum(i < 62 for i in idx)
            npaths = sum(len(r.paths) for r in rows)
            require(
                (lower_counts["dates"], lower_counts["entries"], lower_counts["bars"] * 5, lower_counts["paths"])
                == (len(rows), len(ready), length, npaths),
                "COVERAGE_RECORD",
            )
            require(votes == triggers[p, year] and extra["windows"] == len(ready) * 3, "COVERAGE_SIGNAL")
            counts.update(
                days=len(rows),
                minutes=length,
                paths=npaths,
                votes=votes,
                warm=warm,
                features=len(ready),
                rolls=changes,
                fixed=fixed[p, year],
                added=extra["setups"],
                executed=traded[p, year],
                zeros=lower_counts["zero_volume"],
            )
            frame.append(
                [
                    year,
                    NAMES[p],
                    p,
                    rows[0].date,
                    rows[-1].date,
                    len(rows),
                    length // 15,
                    length // 5,
                    lower_counts["zero_volume"],
                    len({r.symbol for r in rows}),
                    changes,
                    warm,
                    ready[0],
                    len(ready),
                    votes,
                    blocked[p, year],
                    fixed[p, year],
                    npaths,
                    lower_counts["changed_cash"],
                    lower_counts["changed_margin"],
                    extra["setups"],
                    extra["within"],
                    traded[p, year],
                ]
            )
    require(len(frame) == 61 and counts["warm"] == coverage["source"]["warm"] == 620, "COVERAGE_WARMUP")
    for k in ("days", "minutes", "paths", "votes", "features", "rolls"):
        require(counts[k] == coverage["projections"]["total"][k], "COVERAGE_PRIMARY")
    require(
        counts["added"] == follow["signals"]
        and counts["executed"] == follow["tickets"]
        and counts["zeros"] == full["zero_volume"],
        "COVERAGE_SECONDARY",
    )
    publish(HERE / "coverage.csv", csvbytes(frame), check)
    print(dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    audit(parser.parse_args().check)
