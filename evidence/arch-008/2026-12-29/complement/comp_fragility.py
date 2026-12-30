"""Identify the omitted signal in each rolling window and reconcile every loss at the cutoff."""

from __future__ import annotations

from collections import Counter
import argparse

from comp_rules import HERE, HOG, PRIMARY, ANCHOR, DAYS, read, publish, require, src
from comp_book import build, operate
from comp_windows import SIZE, COUNT, OUT as ROLL, marked, ledger
from protect_labels import content

OUT = HERE / "missed-windows.json"


def describe(t, n, raw, pace):
    all_rows = []
    harmed = Counter()
    misses = Counter()
    absent = []
    for i in range(COUNT):
        hi = i + SIZE
        b = operate(t, n, "stress", span=(i, hi), audit=False)
        normal = raw["values"]["stress"][i]
        after = raw["values"]["omit_best_hog"][i]
        lost = [o for o in b.orders if o.signal.p == HOG and o.end < SIZE and o.priced.net > 0]
        best = max(lost, key=lambda z: z.priced.net, default=None)
        require(
            raw["counts"][i] == sum(o.signal.p == HOG for o in b.orders) and normal == marked(b, DAYS[hi - 1]),
            "ORIGINAL",
        )
        if not raw["counts"][i]:
            absent.append(normal)
        outcome = normal
        fixed = 0
        opening = None
        if best:
            opening = DAYS[best.signal.i]
            misses[opening] += 1
            fixed = best.priced.net
            follow = operate(t, n, "stress", span=(i, hi), omit=best.signal.key, audit=False)
            outcome = ledger(follow, "stress")[0][1]
            require(
                outcome == marked(follow, DAYS[hi - 1]) and all(t.signal.key != best.signal.key for t in follow.orders),
                "RESTART_MARKS",
            )
            if normal >= 0 > outcome:
                harmed[opening] += 1
        require(outcome == after, "MISSED")
        all_rows.append(
            dict(
                account=n,
                start=DAYS[i],
                end=DAYS[hi - 1],
                hog_positions=raw["counts"][i],
                missed_entry=opening,
                missed_net=fixed,
                baseline=normal,
                after=outcome,
                replacement=outcome - normal + fixed,
            )
        )
        if i % 40 == 0:
            pace.pace()
    harmed_rows = [r for r in all_rows if r["baseline"] >= 0 > r["after"]]
    left = max((r["start"] for r in harmed_rows), default=None)
    right = min((r["end"] for r in harmed_rows), default=None)
    return all_rows, dict(
        harmed=harmed,
        misses=misses,
        total=sum(harmed.values()),
        without_hog=len(absent),
        absent_negative=sum(x < 0 for x in absent),
        absent_min=min(absent),
        common=[left, right] if left and left <= right else [],
        worst=min(all_rows, key=lambda row: row["after"]),
    )


def evaluate(check=False):
    t = build()
    v = read(ROLL)
    totals = {}
    summary = []
    pace = src.Pacer()
    for n in (PRIMARY, ANCHOR):
        rows, totals[n] = describe(t, n, v[n], pace)
        summary.extend(rows)
        print(n, totals[n]["harmed"], totals[n]["common"], flush=True)
    publish(HERE / "missed-windows.csv", content(summary), check)
    publish(OUT, totals, check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    evaluate(cli.parse_args().check)
