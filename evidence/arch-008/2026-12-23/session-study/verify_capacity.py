"""Cross-check all weekly prefixes against the single-position book and the exported transactions."""

from __future__ import annotations
import argparse
from datetime import date, timedelta
from bisect import bisect_right
from collections import Counter, defaultdict

from session_source import STUDY, read, publish, require
from specialized_eval import archive_series
from weekly_distribution import friday
from weekly_capacity import PROFILES, run as walk
from watch_capacity import book, MODES, TITLES, NAMES
from week_replay import open_row
from verify_csv import entries, rows, cents
from session_confirmation import table
from session_labels import money


def slim():
    raw, _ = archive_series()
    series = []
    horizon = 0
    for row in raw:
        d = {}
        for name in NAMES:
            p, k = name.split("/")
            v = row["events"].get(p, {}).get(k)
            d[p] = {k: v}
            if v:
                for variant in ("base", "delay"):
                    path = v["paths"][variant]
                    if isinstance(path, dict):
                        horizon = max(horizon, len(path["marks"]))
        series.append(dict(day=row["day"], events=d))
    return series, horizon


def reference(b, stop):
    opened = [r for r in b.orders if r.begin < stop]
    closed = [r for r in opened if r.end < stop]
    net = sum(b.net[:stop])
    fee = sum(t.priced.fee_in for t in opened) + sum(t.priced.fee_out for t in closed)
    slip = sum(t.priced.slip_in for t in opened) + sum(t.priced.slip_out for t in closed)
    realized = sum(t.priced.net for t in closed)
    return dict(
        opened=len(opened),
        closed=len(closed),
        fee=fee,
        slip=slip,
        net=net,
        realized=realized,
        mark=net - realized,
        contract="/".join(opened[-1].months) if len(opened) > len(closed) else "",
    )


def csv_checks(data):
    grouped = defaultdict(list)
    for r in rows("watch-trades"):
        grouped[r["账户"]].append(r)
    inspected = 0
    for name, mode in zip(TITLES, MODES, strict=True):
        stats = entries(grouped.pop(name))
        inspected += stats["trades"]
        metric = data["15/base"]["books"][mode]["metric"]
        for key in ("net", "gross", "fee", "slip", "ex3", "trades", "winrate", "factor", "breach"):
            require(stats[key] == metric[key], "SUMMARY_TRADES")
    require(not grouped, "EXTRA_TRADES")
    ref = Counter()
    for record in rows("watch-capacity"):
        clock, case, name = record["执行分钟"], record["情景"], record["账户"]
        total = cents(record["净额元"])
        require(
            total == cents(record["毛额元"]) - sum(cents(record[k]) for k in ("手续费元", "滑点元", "薄量扣减元")),
            "SHARED_COST",
        )
        require(total == sum(cents(record[str(y) + "元"]) for y in range(2021, 2027)), "SHARED_YEARS")
        require(total == sum(cents(record[k + "贡献元"]) for k in ("聚丙烯", "玉米", "燃料油对冲")), "CONTRIBUTIONS")
        ref[clock, case, name] = total
    comparisons = 0
    for record in rows("watch-delta"):
        clock, case = record["执行分钟"], record["情景"]
        change = ref[clock, case, record["加入后"]] - ref[clock, case, record["原账户"]]
        require(
            change == cents(record["净变化元"]) == cents(record["新增净额元"]) - cents(record["被替代净额元"]),
            "PAIRED_CHANGES",
        )
        comparisons += 1
    require(comparisons == len(ref) == 24, "SHARED_SCENARIOS")
    return inspected


def run(check=False):
    stored = read(STUDY / "watch-capacity.json.gz")
    trades = csv_checks(stored)
    source, width = slim()
    days = [r["day"] for r in source]
    first = friday(days[0])
    ends = [
        (first + timedelta(days=7 * j)).isoformat() for j in range((date.fromisoformat(days[-1]) - first).days // 7 + 1)
    ]
    require(len(ends) == 311 and width > 1, "FRIDAYS")
    refs = {}
    targets = {}
    for mode, (_, names, retry) in zip(MODES, PROFILES, strict=True):
        for case in ("base", "stress"):
            k = (mode, case)
            b = book(source, mode, case)[0]
            require(b.net == stored["15/" + case]["books"][mode]["daily"], "DAILY")
            refs[k] = b
            targets[k] = walk(source, ends + [days[-1]], names, retry, case)
    results = []
    held = 0
    for end in ends:
        n = bisect_right(days, end)
        partial = source[:n]
        for j in range(max(0, n - width + 1), n):
            partial[j] = open_row(partial[j], n - j, days[n - 1])
        for mode, (name, names, retry) in zip(MODES, PROFILES, strict=True):
            for case in ("base", "stress"):
                k = (mode, case)
                current = walk(partial, [end], names, retry, case)[end]
                ref = reference(refs[k], n)
                require(current == targets[k][end] and all(current[t] == v for t, v in ref.items()), "FUTURE_CHARGE")
                held += bool(ref["contract"])
                results.append(
                    [
                        end,
                        name,
                        "基础" if case == "base" else "加压",
                        n,
                        ref["opened"],
                        ref["closed"],
                        *[money(ref[v]) for v in ("net", "realized", "mark", "fee", "slip")],
                        ref["contract"],
                    ]
                )
    require(held > 0 and len(results) == 6 * len(ends), "TESTED_POSITIONS")
    table(
        "watch-capacity-weeks",
        "历史周五 组合 成本 截至交易日数 累计开仓 累计平仓 净额元 已实现元 浮动元 手续费元 滑点元 未平合约",
        results,
        check,
    )
    summary = dict(
        fridays=len(ends),
        first=ends[0],
        last=ends[-1],
        comparisons=len(results),
        with_position=held,
        transactions=trades,
        scenarios=24,
        paired=24,
    )
    publish(STUDY / "watch-capacity-check.json", summary, check)
    print(summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    run(p.parse_args().check)
