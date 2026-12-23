"""Historical context only. No writes to the current weekly directory, access to a service or rescheduling."""

from __future__ import annotations
import argparse
from bisect import bisect_right
import csv
from datetime import date, timedelta
from io import StringIO
from statistics import median
from unittest.mock import patch
from session_source import STUDY, FIRST, LAST, publish, require
from weekly_distribution import friday, sliding
from weekly_priority import NAMES, FUEL, CASES, REASONS, timeline
from week_replay import open_row
from cashbook import operate
from entry_diagnostics import retry
from specialized_eval import archive_series
import retry_watch


def longest(flags):
    best = run = 0
    for b in flags:
        run = run + 1 if b else 0
        best = max(best, run)
    return best


def summarize(sequence, sample):
    events = sequence.orders
    weeks = [w for w, _ in sample]
    previous = entries = 0
    pnl = []
    trades = []
    for _, r in sample:
        pnl.append(r["net"] - previous)
        trades.append(r["opened"] - entries)
        entries = r["opened"]
        previous = r["net"]
    finished = [t.priced.net for t in events if sequence.days[t.end] <= weeks[-1]]
    active = [j for j, n in enumerate(trades) if n > 0]
    gaps = [v - u for u, v in zip(active, active[1:])]
    worst = sliding(pnl, 52)
    qtr = sliding(trades, 13)
    return dict(
        weeks=len(weeks),
        last_complete=weeks[-1],
        latest={k: v for k, v in sample[-1][1].items() if k != "reasons"},
        entries=sum(trades),
        active=len(active),
        gap_median=median(gaps) if gaps else None,
        max_empty=longest(v == 0 for v in trades),
        quarter_median=median(qtr),
        quarter_empty=qtr.count(0),
        quarter_count=len(qtr),
        weekly_losses=longest(v < 0 for v in pnl),
        trade_losses=longest(v < 0 for v in finished),
        positive=sum(v > 0 for v in worst),
        windows=len(worst),
        worst=min(worst),
        best=max(worst),
        last=worst[-1],
        all_through_monday=sequence.metric,
    )


def compare_prefix(today, series, reference):
    # Actual unknown future exits are removed, including their charges and outcomes.
    for name in NAMES:
        p, key = name.split("/")
        for case in CASES:
            a = operate(series[name == FUEL], p, key, case=case, weekly=True)
            item = reference[name][case][today]
            closed = [t for t in a.orders if t.leg.reason != "open"]
            fee = sum(t.priced.fee_in + t.priced.fee_out for t in a.orders)
            slip = sum(t.priced.slip_in + t.priced.slip_out for t in a.orders)
            cash = sum(t.priced.net for t in closed)
            require(
                (item["opened"], item["closed"], item["net"]) == (len(a.orders), len(closed), sum(a.net)), "WATCH_CASH"
            )
            counts = item["reasons"]
            require(
                all(
                    a.stages[k] == counts[k]
                    for k in ("occupied", "idle", "unavailable", "budget", "capital", "band", "empty")
                ),
                "HISTORICAL_FLOW",
            )
            require(
                counts["signals"] == sum(bool(r["events"].get(p, {}).get(key)) for r in series[0]), "HISTORICAL_SIGNALS"
            )
            require((item["fee"], item["slip"], item["realized"]) == (fee, slip, cash), "WATCH_CHARGES")
            require(
                item["held"] == next(("/".join(t.months) for t in a.orders if t.leg.reason == "open"), ""), "WATCH_HELD"
            )


def study(check=False):
    full, _ = archive_series()
    # Keep only the three requested keys. Open-row truncation remains independent of matching.
    rows = []
    for v in full:
        values = {}
        for name in NAMES:
            p, key = name.split("/")
            if key in v["events"].get(p, {}):
                values[p] = {key: v["events"][p][key]}
        rows.append(dict(day=v["day"], events=values))
    del full
    days = [r["day"] for r in rows]
    require(days[0] == FIRST and days[-1] == LAST, "HISTORY_DATES")
    first = friday(FIRST)
    ends = [
        (first + timedelta(days=i * 7)).isoformat() for i in range((date.fromisoformat(LAST) - first).days // 7 + 1)
    ]
    horizon = max(
        len(v["marks"])
        for r in rows
        for t in r["events"].values()
        for e in t.values()
        if e
        for k, v in e["paths"].items()
        if k in ("base", "delay") and isinstance(v, dict)
    )
    with patch.object(retry_watch, "SINCE", FIRST):
        stats = timeline(rows, [*ends, LAST])
    second = retry(rows)
    for end in ends:
        n = bisect_right(days, end)
        left = max(n - horizon + 1, 0)
        truncated = [open_row(rows[i], n - i, days[n - 1]) for i in range(left, n)]
        compare_prefix(end, (rows[:left] + truncated, second[:left] + retry(truncated)), stats)
    text = StringIO()
    writer = csv.writer(text, lineterminator="\n")
    stream = StringIO()
    reasons = csv.writer(stream, lineterminator="\n")
    reasons.writerow(["历史周五", "代码", "策略", "成本", "交易日", "开仓", "重试成交", *REASONS.values()])
    writer.writerow(
        "历史周五 代码 策略 成本 本周开仓 本周平仓 本周净变化元 本周重试成交 累计净额元 累计手续费及滑点元 周末持仓 累计已实现元 未平仓净浮动元 累计日末最大回撤元 累计超限笔数 同起点不重试累计元".split()
    )

    def amount(v):
        return f"{v / 100:.2f}"

    data = {}
    for name in NAMES:
        p, key = name.split("/")
        data[name] = {}
        for case in CASES:
            table = stats[name][case]
            sample = [(end, table[end]) for end in ends]
            book = operate(second if name == FUEL else rows, p, key, case=case)
            require(
                table[LAST]["net"] == book.metric["net"] and table[LAST]["dd"] == book.metric["dd"], "LAST_SETTLEMENT"
            )
            old = {}
            for end, r in sample:

                def change(k):
                    return r[k] - old.get(k, 0)

                writer.writerow(
                    [
                        end,
                        name,
                        NAMES[name],
                        "基础" if case == "base" else "加压",
                        change("opened"),
                        change("closed"),
                        amount(change("net")),
                        change("retried"),
                        amount(r["net"]),
                        amount(r["fee"] + r["slip"]),
                        r["held"],
                        amount(r["realized"]),
                        amount(r["mark"]),
                        amount(r["dd"]),
                        r["breach"],
                        amount(r["original"]) if name == FUEL else "",
                    ]
                )
                reasons.writerow(
                    [
                        end,
                        name,
                        NAMES[name],
                        "基础" if case == "base" else "加压",
                        change("days"),
                        change("opened"),
                        change("retried"),
                        *[r["reasons"][k] - old.get("reasons", {}).get(k, 0) for k in REASONS],
                    ]
                )
                old = r
            data[name][case] = summarize(book, sample)
    publish(STUDY / "watch-flow.csv", stream.getvalue().encode("utf-8-sig"), check)
    publish(STUDY / "watch-history.csv", text.getvalue().encode("utf-8-sig"), check)
    publish(
        STUDY / "watch-history.json",
        dict(historical_end=LAST, scored_forward_days=0, comparisons=len(ends) * 6, records=data),
        check,
    )
    print("historical only", len(ends), len(ends) * 6, ends[-1])


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--check", action="store_true")
    study(a.parse_args().check)
