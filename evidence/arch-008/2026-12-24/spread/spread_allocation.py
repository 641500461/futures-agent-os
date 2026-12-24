"""Same-entry, same-exit leg and direction decomposition. Never substitute a component for a trade."""

from __future__ import annotations

import argparse
from collections import Counter
from math import sqrt

from spread_source import HERE, NAMES, PRODUCTS, YEARS, read, publish, require, src
from spread_labels import amount, CASELABEL, percent
from spread_collect import assemble
from spread_account import WALK, calendar, metrics, operate
from spread_eval import OUTPUT, validate_book
from spread_stability import file_buffer

PAIRS = ("base", "stress")
KEYS = "joint first hedge dd first_dd sd first_sd worst first_worst short_net long_net".split()
HEAD = (
    "品种 代码 研究编号 预算 情景 统计期 笔数 双腿笔数 首腿空单 首腿多单 "
    "合计净额元 首腿净额元 第二腿净额元 日末回撤元 同期首腿日末回撤元 日盈亏标准差元 同期首腿日盈亏标准差元 "
    "最差日元 同期首腿最差日元 首腿空向合计净额元 首腿多向合计净额元"
)


def component(t, case, h):
    require(case in PAIRS and 0 <= h < len(t.leg.costs), "ACTUAL_LEG")
    cash = [row[h] for row in t.leg.marks]
    a, b, c, d, tick, last, k = t.leg.costs[h]
    cash[0] -= a + tick if case == "base" else c * k + tick * 2
    cash[-1] -= b + last if case == "base" else d * k + last * 2
    return cash


def stats(steps):
    # Using changes allows both paths to share the same cash origin. Population SD includes idle days.
    peak = dd = value = 0
    for change in steps:
        value += change
        peak = max(peak, value)
        dd = max(dd, peak - value)
    n = len(steps)
    ss = n * sum(v * v for v in steps) - value * value
    return dd, round(sqrt(ss) / n), min(steps)


def split(book, case):
    first = [0] * len(book.days)
    second = [0] * len(first)
    years = sorted(set(d[:4] for d in book.days))
    summary = {y: Counter() for y in ["all", *years]}
    for t in book.orders:
        a = component(t, case, 0)
        pair = len(t.leg.costs) == 2
        b = component(t, case, 1) if pair else [0] * len(a)
        require(
            len(a) == t.end - t.begin + 1 and [v + w for v, w in zip(a, b, strict=True)] == t.priced.pnl, "PAIR_NET"
        )
        first[t.begin : t.end + 1], second[t.begin : t.end + 1] = a, b
        y = book.days[t.begin][:4]
        require(book.days[t.end][:4] == y and t.side in (-1, 1), "EXIT_YEAR")
        direction = "short" if t.side == -1 else "long"
        for name in ("all", y):
            row = summary[name]
            row["trades"] += 1
            row["pairs"] += int(pair)
            row[direction] += 1
            row[direction + "_net"] += t.priced.net
    require([a + b for a, b in zip(first, second, strict=True)] == book.net, "DAILY_COMPONENT")
    lo = 0
    for y, row in summary.items():
        if y == "all":
            j, a, b = book.net, first, second
        else:
            hi = lo
            while hi < len(first) and book.days[hi].startswith(y):
                hi += 1
            j, a, b = book.net[lo:hi], first[lo:hi], second[lo:hi]
            lo = hi
        row["joint"], row["first"], row["hedge"] = sum(j), sum(a), sum(b)
        row["dd"], row["sd"], row["worst"] = stats(j)
        row["first_dd"], row["first_sd"], row["first_worst"] = stats(a)
        require(row["short_net"] + row["long_net"] == row["joint"] == row["first"] + row["hedge"], "ALLOCATION")
        require(row["short"] + row["long"] == row["trades"], "SIDES")
    require(lo == len(first) and summary["all"]["dd"] == book.metric["dd"], "DRAWDOWN")
    return summary


def policy(choices):
    plan = {}
    for year in YEARS[2:]:
        pick = choices[str(year)]["pick"]
        if pick:
            key, tier = pick.split("-")
            plan[year] = key, int(tier)
        else:
            plan[year] = None
    return plan


def run(check=False):
    records = read(OUTPUT)["products"]
    archive = assemble(True)
    pace = src.Pacer()
    buffer, writer = file_buffer(HEAD)
    tally = Counter()
    for p in PRODUCTS:
        x = calendar(archive, p)
        plan = policy(records[p]["choices"])
        for name, item in records[p]["scores"].items():
            for case in PAIRS:
                book = operate(x, case, policy=plan) if name == WALK else operate(x, case, item["key"], item["tier"])
                validate_book(book, case)
                require(metrics(book) == item["metrics"][case], "REPLAY_DRIFT")
                tally["books"] += 1
                for y, result in split(book, case).items():
                    lead = [NAMES[p], p, name, percent(item["tier"]), CASELABEL[case], y]
                    nums = [result[k] for k in ("trades", "pairs", "short", "long")]
                    writer.writerow([*lead, *nums, *[amount(result[k]) for k in KEYS]])
                    tally["slices"] += 1
                    if y == "all" and result["pairs"]:
                        tally["paired"] += 1
                        for what in ("dd", "sd"):
                            tally["lower_" + what] += int(result[what] < result["first_" + what])
            pace.pace()
    require(tally["books"] == 1460 and tally["slices"] == 10180, "ALLOCATION_SHAPE")
    publish(HERE / "leg-risk.csv", buffer.getvalue().encode("utf-8-sig"), check)
    print(tally)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    run(parser.parse_args().check)
