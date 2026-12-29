"""Rebook on execution calendars shared with the preceding study and reconcile controls."""

from __future__ import annotations

import argparse
from transfer_rules import (
    HERE,
    SPECS,
    DAYS,
    STARTS,
    PRODUCTS,
    build,
    publish,
    read,
    require,
    src,
    WINDOWS as BOOKS,
    PRIOR,
    PAIRS,
)
from transfer_eval import CASH
from balance_mixed import schedules, aggregate, effects, triplet, MODES, VERBS, TIMES, N, P, observe, schedule_panel
from protect_book import operate, summary
from protect_labels import content, amount as money

OUTPUT = HERE / "mixed.json.gz"
PATH_KEYS = tuple((p, k) for n in BOOKS for p, k, t in SPECS[n].rules)
COMPARED = [(a, b) for _, a, b in PAIRS if a in BOOKS and b in BOOKS]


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


def write(paths, check):
    controls = read(PRIOR / "mixed.json.gz")
    hits = 0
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
            for name in BOOKS:
                reference = controls[y][mode]["paths"].get(name)
                if reference:
                    require(data[name] == reference, "MATCHED_MIXED_" + name)
                    hits += 1
            for name, new in COMPARED:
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
    require(hits >= 4, "NO_CONTROLS")
    print("Previous calendars", hits * N, flush=True)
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
