"""Partition annual restarts without sharing a day within a partition. No new trading rule."""

from __future__ import annotations

import argparse
from statistics import median
from slow_rules import HERE, DAYS, FIRST, BOTH, read, publish, require, src
from slow_eval import PERIOD
from slow_windows import RAW, COUNT, SIZE
from slow_compare import comparisons
from protect_labels import content

BLOCKS = HERE / "partitions.json.gz"
TABLE = HERE / "partitions.csv"
FIELDS = ("earned", "protected", "both", "flat", "positive", "prior_positive", "negative", "exposed")


def layout(first):
    intervals, extra = divmod(len(DAYS) - first, SIZE)
    require(intervals > 0 and COUNT == len(DAYS) - SIZE + 1, "SHAPE")
    for offset in range(extra + 1):
        keys = list(range(first + offset, COUNT, SIZE))
        require(len(keys) == intervals and keys[-1] + SIZE <= len(DAYS), "NO_SHORT")
        yield keys


def span(a, b, i):
    u, v = a[i], b[i]
    return dict(
        first=DAYS[i],
        last=DAYS[i + SIZE - 1],
        before=u[1],
        after=v[1],
        delta=v[1] - u[1],
        before_dd=u[5],
        after_dd=v[5],
        delta_dd=v[5] - u[5],
        before_trades=u[2] + u[3],
        after_trades=v[2] + v[3],
        before_open=u[3],
        after_open=v[3],
    )


def partition(a, b, first):
    observations = []
    start = end = None
    for starts in layout(first):
        points = [span(a, b, i) for i in starts]
        if not start:
            start = points
        end = points
        observations.append(
            dict(
                earned=sum(g["delta"] > 0 for g in points),
                protected=sum(g["delta_dd"] < 0 for g in points),
                both=sum(g["delta_dd"] <= 0 and g["delta"] > 0 for g in points),
                flat=sum(g["delta"] == 0 for g in points),
                positive=sum(g["after"] > 0 for g in points),
                prior_positive=sum(g["before"] > 0 for g in points),
                negative=sum(g["after"] < 0 for g in points),
                exposed=sum(g["after_trades"] > 0 for g in points),
            )
        )
    require(start and end and start[0]["first"] == DAYS[first] and end[-1]["last"] == DAYS[-1], "ENDPOINTS")
    summary = dict(size=SIZE, length=len(start), offsets=len(observations))
    for field in FIELDS:
        levels = [v[field] for v in observations]
        summary.update({field + "_min": min(levels), field + "_median": median(levels), field + "_max": max(levels)})
    return dict(summary=summary, early=start, late=end)


def evaluate(check=False):
    series = read(RAW)
    details = {}
    rows = []
    pace = src.Pacer()
    for kind, k, left, right in comparisons([]):
        for year in PERIOD:
            slot = details.setdefault(k, {}).setdefault(str(year), {})
            for cost in BOTH:
                v = partition(series[left]["ledger"][cost], series[right]["ledger"][cost], FIRST[year])
                slot.setdefault(cost, {})[kind] = v
                rows.append(
                    dict(rule=k, comparison=kind, before=left, after=right, restart=year, cost=cost, **v["summary"])
                )
        pace.pace()
    publish(BLOCKS, details, check)
    publish(TABLE, content(rows), check)
    print("Non-overlapping comparisons", len(rows), "starting offsets", sum(v["offsets"] for v in rows))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--verify", action="store_true")
    evaluate(cli.parse_args().verify)
