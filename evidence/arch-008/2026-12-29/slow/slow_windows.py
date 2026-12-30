"""Paired 252-exchange-session restarts and leave-year-out ledgers, independent of selection."""

from __future__ import annotations
import argparse
from slow_rules import HERE, PREV, YEARS, DAYS, FIRST, BOTH, require, src, read, publish
from slow_book import build, view, schedule, operate, ONE, ORIGINAL, ORIGINALS, BENCH
from slow_compare import comparisons
from slow_eval import PERIOD, SUMMARY
from next_years import summarize as describe_year
from next_increment import paired
from solo_windows import SCENARIOS, restarted
from comp_windows import SIZE, COUNT, summarize
from protect_labels import content

RAW = HERE / "windows.json.gz"
SUMMARY_WINDOWS = HERE / "rolling.json"
DATE_TESTS = HERE / "year-checks.csv"
PAIR = HERE / "window-pairs.csv"
ORDERED = tuple(k for k in BENCH if k != "original")
require(SIZE == 252 and COUNT == len(DAYS) - SIZE + 1, "SIZE")


def window_all(w, mode, pace):
    rows = {case: [] for case in SCENARIOS}
    ledger = {c: [] for c in BOTH}
    for i in range(COUNT):
        cash, base, stress = restarted(w, mode, i)
        for c, x in cash.items():
            rows[c].append(x)
        ledger["base"].append(base)
        ledger["stress"].append(stress)
        if i % 144 == 0:
            pace.pace()
    return dict(series=rows, ledger=ledger)


def validate_originals(data):
    saved = read(PREV / "windows.json.gz")
    friday = read(PREV / "calendar-stress.json.gz")["accounts"]["F"]["windows"]
    for k in ORIGINALS:
        earlier = friday if k == "audit-F" else saved[k]
        require(data[k] == earlier, "PUBLISHED_RESTART_" + k)


def show(data):
    rows = []
    details = {}
    for k, v in data.items():
        for y in PERIOD:
            first = FIRST[y]
            report = details.setdefault(k, {})[str(y)] = {}
            for case, values in v["series"].items():
                # Store the raw distribution here. All paired contrasts are below.
                info = summarize(values, first, values)
                for field in ("better", "worse"):
                    info.pop(field)
                if case in BOTH:
                    dated = v["ledger"][case][first:]
                    info.update(
                        open_ends=sum(a[3] for a in dated),
                        idle=sum(a[2] + a[3] == 0 for a in dated),
                        worst_dd=max(a[5] for a in dated),
                    )
                require(info["negative"] + info["positive"] + info["zero"] == info["n"] == COUNT - first, "WINDOW_ROWS")
                report[case] = info
                rows.append(
                    dict(
                        account=k,
                        restart=y,
                        case=case,
                        **{
                            field: info.get(field)
                            for field in (
                                "n",
                                "positive",
                                "negative",
                                "zero",
                                "median",
                                "p05",
                                "minimum",
                                "maximum",
                                "worst_start",
                                "worst_end",
                                "disjoint",
                                "open_ends",
                                "idle",
                                "worst_dd",
                            )
                        },
                    )
                )
    pairs = []
    for kind, k, old, new in comparisons([]):
        for y in PERIOD:
            for c in BOTH:
                begin = FIRST[y]
                diff = paired(data[old]["ledger"][c][begin:], data[new]["ledger"][c][begin:])
                require(diff["count"] == COUNT - begin, "WINDOW_PAIRS")
                row = dict(rule=k, comparison=kind, before=old, after=new, restart=y, cost=c, **diff)
                pairs.append(row)
    return details, rows, pairs


def windows(check):
    t = build()
    a = schedule(t)
    data = {}
    pace = src.Pacer()
    for j, k in enumerate(BENCH, 1):
        data[k] = window_all(a[k, False], ORIGINAL if k == "original" else ONE, pace)
        if j % 5 == 0 or j == len(BENCH):
            print("Replayed", j, "of", len(BENCH), flush=True)
    validate_originals(data)
    summary, rows, pairs = show(data)
    publish(RAW, data, check)
    publish(SUMMARY_WINDOWS, summary, check)
    publish(HERE / "windows.csv", content(rows), check)
    publish(PAIR, content(pairs), check)
    print("Starts", len(data) * COUNT, "paired", len(pairs), flush=True)


def subsets(t, w):
    """Preserve the same incumbent tie-break when a year is suppressed."""
    yield "all", "", w, {}
    for y in YEARS:
        yield "only", str(y), w, dict(year=y, last=y)
        kept = [s for s in w.slots if DAYS[s.i][:4] != str(y)]
        test = view(t, events=kept)
        require(all(w.agenda()[i] == group for i, group in test.agenda().items()), "SAME_PRIORITY")
        yield "skip", str(y), test, {}


def calendar(check):
    t = build()
    ref = read(SUMMARY)["accounts"]
    rows = []
    pace = src.Pacer()
    for k in ORDERED:
        for mode, y, w, options in subsets(t, view(t, [k])):
            for c in BOTH:
                b = operate(w, c, check=True, **options)
                score = describe_year(b, mode, y)
                if mode == "all":
                    prior = ref[k]["baseline"]["2021"][c]
                    require(
                        all(prior[u] == score[u] for u in ("net", "gross", "slip", "fee", "dd", "trades", "ex3")),
                        "REBOOK",
                    )
                rows.append(dict(account=k, cost=c, period=mode, year=y, **score))
        pace.pace()
    require(len(rows) == len(ORDERED) * len(BOTH) * (1 + len(YEARS) * 2), "SINGLE_YEARS")
    publish(DATE_TESTS, content(rows), check)
    print("Whole, isolated or omitted years", len(rows), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--annual", action="store_true")
    args = parser.parse_args()
    (calendar if args.annual else windows)(args.verify)
