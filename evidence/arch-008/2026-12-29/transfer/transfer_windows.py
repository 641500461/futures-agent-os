"""Compare fresh one-year cash ledgers with the same periods in the continuously funded account."""

from __future__ import annotations

import argparse
from itertools import accumulate
from transfer_rules import HERE, DAYS, BOTH, SPECS, build, publish, read, require, src, WINDOWS as ACCOUNTS, PRIOR
from transfer_eval import CASH
from balance_windows import describe, marked, slice_panel, SIZE, COUNT
from protect_labels import CASES, content, amount as money

OUTPUT = HERE / "windows.json.gz"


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
    controls = read(PRIOR / "windows.json.gz")
    overlap = set(ACCOUNTS) & set(controls)
    require(bool(overlap) and all(controls[n] == out[n] for n in overlap), "CONTROL_WINDOWS")
    print("Prior windows reproduced", len(overlap) * COUNT * len(BOTH))
    publish(OUTPUT, out, check)
    export(out, check)


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--check", action="store_true")
    evaluate(arg.parse_args().check)
