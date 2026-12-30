"""Overlapping 252-session restarts from cash, with liquidation allowance at the observed cutoff."""

from __future__ import annotations
import argparse
from solo_eval import NAMES, MODES, ROT, SUMMARY, RANK, POOL, PRODUCT, schedule
from solo_book import LAG, build
from solo_rules import PLAN, DAYS, FIRST, CORE, HERE, require, read, publish, src
from quality_book import operate
from comp_windows import SIZE, COUNT, ledger, marked, summarize
from protect_labels import content

RESULT = HERE / "windows.json.gz"
SUMMARY_WINDOWS = HERE / "rolling.json"
SCENARIOS = ("base", "stress", "extra_tick_fixed", "omit_best", *LAG)
require(SIZE == PLAN["design"]["window"] and COUNT == len(DAYS) - SIZE + 1, "ROLLING")


def restarted(w, mode, i):
    span = (i, i + SIZE)
    last = DAYS[i + SIZE - 1]

    def run(case="stress", **opts):
        return operate(w, mode, case, span=span, audit=False, **opts)

    b = run()
    normal = ledger(run("base"), "base")[0]
    stress = ledger(b, "stress")[0]
    after = marked(b, last)
    require(stress[1] == after, "CUTOFF")
    winner = max((o for o in b.orders if o.end < SIZE and o.priced.net > 0), key=lambda o: o.priced.net, default=None)
    if winner:
        without = run(omit=winner.signal.key)
        require(without.flow["miss"] == 1, "CLOSED_BEST")
        best = marked(without, last)
    else:
        best = after
    cash = dict(base=normal[1], stress=after, extra_tick_fixed=marked(b, last, more=1), omit_best=best)
    cash.update({c: marked(run(c), last) for c in LAG})
    require(cash["extra_tick_fixed"] <= cash["stress"] and tuple(cash) == SCENARIOS, "TICK")
    return cash, normal, stress


def window_all(w, k, pace):
    cash = {c: [] for c in SCENARIOS}
    baselines = {"base": [], "stress": []}
    for i in range(COUNT):
        m, n, s = restarted(w, MODES[k], i)
        for name, value in m.items():
            cash[name].append(value)
        baselines["base"].append(n)
        baselines["stress"].append(s)
        if pace and not i % 100:
            pace.pace()
    return dict(series=cash, ledger=baselines)


def analyze(data):
    result = {}
    rows = []
    for k, obs in data.items():
        ref = CORE[PRODUCT[k]] if k != POOL else k
        records = result[k] = {}
        for y in (2021, 2023, 2025):
            if k in ROT and y < 2023:
                continue
            start = FIRST[y]
            values = records[str(y)] = {}
            for case, days in obs["series"].items():
                ctrl = data[ref]["series"][case]
                d = summarize(days, start, ctrl)
                if case in ("base", "stress"):
                    marks = obs["ledger"][case][start:]
                    d["open_ends"] = sum(v[3] for v in marks)
                    d["flat_all"] = sum(v[2] + v[3] == 0 for v in marks)
                    d["max_dd"] = max(v[5] for v in marks)
                values[case] = d
                require(d["positive"] + d["negative"] + d["zero"] == d["n"] == COUNT - start, "CENSUS")
                rows.append(
                    dict(
                        rule=k,
                        control=ref,
                        year=y,
                        case=case,
                        **{
                            key: d[key]
                            for key in (
                                "n",
                                "positive",
                                "negative",
                                "zero",
                                "minimum",
                                "median",
                                "p05",
                                "maximum",
                                "worst_start",
                                "worst_end",
                                "disjoint",
                                "better",
                                "worse",
                            )
                        },
                        idle=d.get("flat_all"),
                        mark_open=d.get("open_ends"),
                        worst_dd=d.get("max_dd"),
                    )
                )
    return result, rows


def evaluate(check=False):
    require(SUMMARY.is_file(), "FULL_METRICS")
    t = build()
    a = schedule(t, read(RANK))
    pace = src.Pacer()
    data = {}
    for k in NAMES:
        data[k] = window_all(a[k, False], k, pace)
        if len(data) % 5 == 0:
            print("Completed", len(data), "of", len(NAMES), flush=True)
    report, rows = analyze(data)
    publish(RESULT, data, check)
    publish(SUMMARY_WINDOWS, report, check)
    publish(HERE / "windows.csv", content(rows), check)
    print(len(NAMES), COUNT, SCENARIOS)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--verify", action="store_true")
    evaluate(p.parse_args().verify)
