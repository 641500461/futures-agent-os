"""Every possible one-year flat start, with and without an explicit end-of-window closing reserve."""

from __future__ import annotations

import argparse
from itertools import accumulate
from balance_rules import HERE, DAYS, BOTH, PRODUCTS, SPECS, Panel, build, publish, read, require, src
from balance_eval import CASH
from protect_book import operate
from protect_labels import CASES, content, amount as money

DESIGN = read(HERE / "sensitivity.json")
ACCOUNTS = DESIGN["window_accounts"]
SIZE = 252
COUNT = len(DAYS) - SIZE + 1
OUTPUT = HERE / "windows.json.gz"
require(COUNT == 1195 and len(ACCOUNTS) == 8 and list(BOTH) == DESIGN["window_costs"], "WINDOW_SCOPE")


def slice_panel(x, start):
    """Complete older fills for validation only. No entry proposals after the requested final mark."""
    require(0 <= start < COUNT, "WINDOW_INDEX")
    end = start + SIZE
    span = x.days[start : end + 20]
    padding = (None,) * (len(span) - SIZE)
    return Panel(span, {p: x.signals[p][start:end] + padding for p in PRODUCTS})


def marked(x, s, c, rolling):
    b = operate(x, s, c)
    require(all(t.begin < SIZE for t in b.orders), "POST_END")
    net = sum(b.net[:SIZE])
    # Do not recognize any later movement, future fill fee, or eventual P&L of an open position.
    actual = held = reserve = 0
    for t in b.orders:
        if t.end >= SIZE:
            held += 1
            actual += sum(sum(r) for r in t.leg.marks[: SIZE - t.begin]) - t.priced.slip_in - t.priced.fee_in
            reserve += x.signals[t.products[0]][t.begin][t.key]["friction"]
        else:
            actual += t.priced.net
    require(net == actual and held <= s.slots, "AS_OF_VALUATION")
    return [rolling, net, net - reserve, held, len(b.orders)]


def outcome(rows, col):
    a = [v[col] for v in rows]
    i = min(range(len(a)), key=lambda i: a[i])
    return dict(
        count=len(a),
        loss=sum(t < 0 for t in a),
        flat=a.count(0),
        positive=sum(t > 0 for t in a),
        low=a[i],
        median=sorted(a)[len(a) // 2],
        high=max(a),
        start=DAYS[i],
        end=DAYS[i + SIZE - 1],
    )


def describe(rows):
    require(len(rows) == COUNT, "ALL_STARTS")
    return dict(
        continuous=outcome(rows, 0),
        restart=outcome(rows, 1),
        reserved=outcome(rows, 2),
        changed=sum(r != s for r, s, *_ in rows),
        open=sum(v[3] > 0 for v in rows),
        lost_positive=sum(v[0] > 0 >= v[1] for v in rows),
        became_positive=sum(v[1] > 0 >= v[0] for v in rows),
    )


def export(out, check):
    details = []
    overview = []
    for n in ACCOUNTS:
        for c in BOTH:
            t = out[n][c]
            label = {"账户": n, "成本": CASES[c]}
            for i, (r, z, w, h, f) in enumerate(t["observations"]):
                details.append(
                    {
                        **label,
                        "起点": DAYS[i],
                        "末日": DAYS[i + SIZE - 1],
                        "连续账户变动元": money(r),
                        "空仓重启净额元": money(z),
                        "重启与连续差异元": money(z - r),
                        "另留退出余量后元": money(w),
                        "末日仍有持仓": h,
                        "入场数": f,
                    }
                )
            stats = t["summary"]
            for k, label2 in (("continuous", "连续账户"), ("restart", "空仓重启"), ("reserved", "另留加压往返成本")):
                v = stats[k]
                overview.append(
                    {
                        **label,
                        "口径": label2,
                        "全部窗口": v["count"],
                        "盈利": v["positive"],
                        "零": v["flat"],
                        "亏损": v["loss"],
                        "最差净额元": money(v["low"]),
                        "中位数元": money(v["median"]),
                        "最高元": money(v["high"]),
                        "最差起点": v["start"],
                        "最差结束": v["end"],
                        "重启末日未平仓窗口": stats["open"],
                        "重启由正转为非正": stats["lost_positive"],
                        "重启由非正转为正": stats["became_positive"],
                    }
                )
    publish(HERE / "window-detail.csv", content(details), check)
    publish(HERE / "window-summary.csv", content(overview), check)


def evaluate(check=False):
    x, _ = build()
    cash = read(CASH)["2021"]
    pace = src.Pacer()
    curves = {(n, c): list(accumulate(cash["daily"][n][c]["net"], initial=0)) for n in ACCOUNTS for c in BOTH}
    out = {n: {c: dict(observations=[]) for c in BOTH} for n in ACCOUNTS}
    for i in range(COUNT):
        chart = slice_panel(x, i)
        for (n, c), arr in curves.items():
            values = marked(chart, SPECS[n], c, arr[i + SIZE] - arr[i])
            out[n][c]["observations"].append(values)
        if i % 5 == 4:
            pace.pace()
        if (i + 1) % 200 == 0 or i == COUNT - 1:
            print("252-date flat starts", i + 1, COUNT, (i + 1) * len(curves), flush=True)
    for n in ACCOUNTS:
        for c in BOTH:
            v = out[n][c]
            values = v["observations"]
            stats = v["summary"] = describe(values)
            require(values[0][0] == values[0][1], "FIRST_MARK")
            require(stats["continuous"]["loss"] == cash["daily"][n][c]["journey"]["losing"], "ROLLING")
            require(stats["continuous"]["low"] == cash["scores"][n][c]["rolling"]["weakest"], "ROLLING_WORST")
    publish(OUTPUT, out, check)
    export(out, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
