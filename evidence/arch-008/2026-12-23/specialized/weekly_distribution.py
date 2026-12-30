"""Historical week-by-week occupancy, cash and concentration. Overlapping windows are descriptive."""

from __future__ import annotations
from collections import Counter
from datetime import date, timedelta
from statistics import median
import argparse
from market_scope import PRODUCTS, NAMES, HERE, read, publish, require
from cashbook import operate
from specialized_eval import archive_series, TARGET
from specialized_rules import studies
from specialized_tables import money, save_table


def friday(iso):
    d = date.fromisoformat(iso)
    require(d.weekday() <= 4, "WEEKEND_SESSION")
    return d + timedelta(days=4 - d.weekday())


def sliding(values, n):
    return [sum(values[i : i + n]) for i in range(len(values) - n + 1)]


def longest(series):
    run = best = 0
    for v in series:
        run = 0 if v else run + 1
        best = max(best, run)
    return best


def distribution(book):
    left = friday(book.days[0])
    finish = date.fromisoformat(book.days[-1])
    weeks = [left + timedelta(days=i * 7) for i in range((finish - left).days // 7 + 1)]
    weekly = Counter()
    starts = Counter()
    for d, v in zip(book.days, book.net, strict=True):
        weekly[friday(d)] += v
    for trade in book.orders:
        starts[friday(book.days[trade.begin])] += 1
    entries = [starts[w] for w in weeks]
    pnl = [weekly[w] for w in weeks]
    year_net = sliding(pnl, 52)
    block = sliding(entries, 13)
    require(
        sum(pnl) == sum(v for day, v in zip(book.days, book.net, strict=True) if day <= weeks[-1].isoformat()),
        "WEEK_TOTAL",
    )
    return dict(
        through=weeks[-1].isoformat(),
        weeks=len(weeks),
        with_entry=sum(v > 0 for v in entries),
        longest_without=longest(entries),
        starting=sum(entries),
        median_13=median(block),
        zero_13=block.count(0),
        windows_52=len(year_net),
        positive_52=sum(n > 0 for n in year_net),
        pct_52=round(100 * sum(n > 0 for n in year_net) / len(year_net), 2),
        worst_52=min(year_net),
        median_52=round(median(year_net)),
        last_52=year_net[-1],
        peak_52=max(year_net),
    )


def compile_distributions(check=False):
    series, _ = archive_series()
    template = read(TARGET)
    results = {}
    table = []
    for p in PRODUCTS:
        results[p] = {}
        for s in studies(p, True):
            book = operate(series, p, s.key)
            cmp = template["controls"][p] if s.kind == "prior" else template["fixed"][p]["budget"][s.key]
            require(cmp["metrics"]["base"] == book.metric, "WEEKLY_CASH")
            stats = distribution(book)
            results[p][s.key] = stats
            table.append(
                [
                    NAMES[p],
                    p,
                    s.title,
                    s.key,
                    stats["through"],
                    stats["weeks"],
                    stats["with_entry"],
                    stats["longest_without"],
                    stats["median_13"],
                    stats["zero_13"],
                    stats["windows_52"],
                    stats["positive_52"],
                    stats["pct_52"],
                    *[money(stats[k]) for k in ("worst_52", "median_52", "last_52", "peak_52")],
                ]
            )
    publish(HERE / "weekly-history.json", results, check)
    save_table(
        "weekly-history.csv",
        "品种 代码 规则 标识 最后完整周 总周数 有开仓周数 最长无开仓周数 连续13周开仓笔数中位数 无开仓13周窗口数 52周窗口数 盈利52周窗口数 盈利窗口占比% 最低净额元 净额中位数元 最后52周元 最高净额元".split(),
        table,
        check,
    )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    compile_distributions(parser.parse_args().check)
