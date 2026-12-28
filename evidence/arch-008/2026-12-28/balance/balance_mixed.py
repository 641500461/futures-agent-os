"""Illustrative execution sensitivity. All paths share a timestamp schedule chosen without viewing any return."""

from __future__ import annotations

import argparse
from math import ceil
import numpy as np
from balance_rules import HERE, SPECS, DAYS, STARTS, PRODUCTS, Panel, build, publish, read, require, src
from balance_eval import CASH
from protect_book import operate, summary, cost_and_path
from protect_eval import healthy
from protect_labels import content, amount as money

PLAN = read(HERE / "mechanisms.json")
BOOKS = PLAN["books"]
P = PLAN["mixed"]
TIMES = tuple(cost_and_path(k)[0] for k in P["scenarios"])
MODES = tuple(P["miss"])
N = P["draws"]
OUTPUT = HERE / "mixed.json.gz"
VERBS = {"never": "只改变入场时间", "one_in_ten": "改变入场并随机漏单"}
PATH_KEYS = tuple((p, k) for n in BOOKS for p, k, t in SPECS[n].rules)
require(
    TIMES == ("base", "plus5", "plus10", "delay") and list(STARTS) == PLAN["starts"] and P["cost"] == "stress", "DESIGN"
)


def schedules():
    rng = np.random.default_rng(P["seed"])
    for trial in range(N):
        # A single common market-day shock, independent of access to any chosen book.
        times = rng.integers(0, len(TIMES), size=len(DAYS))
        missed = rng.integers(0, 10, size=len(DAYS)) == 0
        yield times, missed


def menu(x):
    """Only relocate the execution path. Preserve the whole entry policy even for a failed opening."""
    options = {}
    for p in PRODUCTS:
        keys = {k for q, k in PATH_KEYS if q == p}
        rows = []
        for i, events in enumerate(x.signals[p]):
            entries = {k: t for k, t in (events or {}).items() if k in keys}
            if not entries:
                continue
            alternatives = []
            for case in (*TIMES, None):
                alternatives.append(
                    {k: {**e, "paths": {"base": e["paths"][case] if case else "empty"}} for k, e in entries.items()}
                )
            rows.append((i, alternatives))
        options[p] = rows
    return options


def schedule_panel(mapping, times, missing=None):
    data = {}
    for p, rows in mapping.items():
        seq = [None] * len(DAYS)
        for i, alternatives in rows:
            seq[i] = alternatives[-1 if missing is not None and missing[i] else times[i]]
        data[p] = tuple(seq)
    return Panel(DAYS, data)


def observe(b):
    m = summary(b, True)
    return dict(
        trades=m["trades"],
        net=m["net"],
        dd=m["dd"],
        tail=m["after_both"],
        year=m["annual"],
        clean=healthy(m),
        breach=m["breach"],
        cohort=m["cohort_over"],
    )


def quantiles(values):
    order = sorted(values)
    return [order[ceil(q * len(order) / 100) - 1] for q in (5, 50, 95)]


def aggregate(rows):
    require(len(rows) == N, "SCHEDULES")
    out = {k: quantiles([r[k] for r in rows]) for k in ("net", "dd", "tail", "trades")}
    keys = rows[0]["year"]
    out.update(
        positive=sum(t["net"] > 0 for t in rows),
        positive_tail=sum(t["tail"] > 0 for t in rows),
        worst=min(t["net"] for t in rows),
        maximum=max(t["dd"] for t in rows),
        all_positive=sum(min(t["year"].values()) > 0 for t in rows),
        clean=sum(t["clean"] for t in rows),
        years={k: sum(t["year"][k] > 0 for t in rows) for k in keys},
    )
    return out


def effects(a, b):
    require(len(a) == len(b) == N, "MATCHED_DAYS")
    out = {}
    for k in ("net", "dd", "tail"):
        values = [v[k] - u[k] for u, v in zip(a, b, strict=True)]
        out[k] = dict(margins=quantiles(values), up=sum(v > 0 for v in values), same=values.count(0))
    return out


def triplet(what, values):
    return {what + label + "元": money(v) for label, v in zip(("第5分位", "中位", "第95分位"), values, strict=True)}


def write(paths, check):
    overview = []
    differences = []
    out = {}
    for y, d in paths.items():
        out[y] = {}
        for mode, data in d.items():
            key = {"起点": y, "情景": VERBS[mode], "次数": N}
            outcomes = {k: aggregate(data[k]) for k in BOOKS}
            for name, t in outcomes.items():
                overview.append(
                    {
                        **key,
                        "账户": name,
                        "盈利次数": t["positive"],
                        "剔除后盈利次数": t["positive_tail"],
                        "每年均正次数": t["all_positive"],
                        "没有超限次数": t["clean"],
                        "最低净额元": money(t["worst"]),
                        **triplet("净额", t["net"]),
                        **triplet("回撤", t["dd"]),
                        **triplet("剔除后", t["tail"]),
                        "回撤最高元": money(t["maximum"]),
                        "成交中位数": t["trades"][1],
                        **{str(yr) + "盈利次数": t["years"].get(str(yr)) for yr in range(2021, 2027)},
                    }
                )
            changes = {}
            for i, j in P["comparisons"]:
                name, new = BOOKS[i], BOOKS[j]
                q = changes[name + ">" + new] = effects(data[name], data[new])
                row = {**key, "原账户": name, "新账户": new}
                for v, caption in (("net", "净额"), ("dd", "回撤"), ("tail", "剔除后")):
                    row.update(
                        {
                            caption + "增加次数": q[v]["up"],
                            caption + "持平次数": q[v]["same"],
                            **triplet(caption + "变化", q[v]["margins"]),
                        }
                    )
                differences.append(row)
            out[y][mode] = dict(summary=outcomes, changes=changes, paths=data)
    publish(OUTPUT, out, check)
    publish(HERE / "mixed.csv", content(overview), check)
    publish(HERE / "mixed-pairs.csv", content(differences), check)
    print("Execution stress", len(overview) * N, "ledgers", len(differences) * N, "matched changes", flush=True)


def evaluate(check=False):
    x, _ = build()
    options = menu(x)
    cash = read(CASH)
    pace = src.Pacer()
    paths = {str(y): {mode: {n: [] for n in BOOKS} for mode in MODES} for y in STARTS}
    for i, case in enumerate(P["scenarios"]):
        fixed = schedule_panel(options, [i] * len(DAYS))
        for year in STARTS:
            for n in BOOKS:
                b = operate(fixed, SPECS[n], "stress", first=year)
                require(summary(b, True) == cash[str(year)]["scores"][n][case], "MATCH_SINGLE_" + case)
        pace.pace()
    for step, (times, missing) in enumerate(schedules(), 1):
        for mode in MODES:
            choice = schedule_panel(options, times, missing if mode == "one_in_ten" else None)
            for year in STARTS:
                for n in BOOKS:
                    b = operate(choice, SPECS[n], P["cost"], first=year)
                    paths[str(year)][mode][n].append(observe(b))
                pace.pace()
        if step % 64 == 0:
            print("Variable waits", step, N, step * len(BOOKS) * len(MODES) * len(STARTS), flush=True)
    write(paths, check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
