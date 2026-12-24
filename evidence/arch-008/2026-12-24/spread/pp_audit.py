"""Truncate every historical Friday, including unrealized marks. Never touch the weekly store."""

from __future__ import annotations
import argparse
import csv
from datetime import date, timedelta
from bisect import bisect_right
from io import StringIO
from unittest.mock import patch
from decimal import Decimal
from spread_source import HERE, MEDIUM, DAYS, require, publish
import weekly_pp_budget as pp
from weekly_capacity import run
from week_replay import open_row
from watch_capacity import finer
from specialized_eval import archive_series
from weekly_distribution import friday


def rows(raw):
    return [
        {
            "day": v["day"],
            "events": {
                p: {key: v["events"][p][key]}
                for name in pp.SCOPES["三条共用"]
                for p, key in [name.split("/")]
                if key in v["events"].get(p, {})
            },
        }
        for v in raw
    ]


def audit(check=False):
    full, _ = archive_series()
    hist = rows(full)
    require([v["day"] for v in hist] == list(DAYS), "ARCHIVE_RANGE")
    first = friday(DAYS[0])
    count = (date.fromisoformat(DAYS[-1]) - first).days // 7 + 1
    require(count == 311, "WEEKS")
    ends = [(first + timedelta(weeks=j)).isoformat() for j in range(count)] + [DAYS[-1]]
    reference = list(csv.DictReader((MEDIUM / "watches.csv").open(encoding="utf-8-sig")))
    cases = {}
    n = 0
    fine = rows(finer(full))
    for scope, names in pp.SCOPES.items():
        for case in pp.COSTS:
            for x in (False, True):
                values = run(hist, ends, names, True, case, expanded=x)
                small = run(fine, ends, names, True, case, expanded=x)
                require(values == small, "WEEKLY_FINE")
                if not x:
                    prior = reference[(0 if scope == "仅聚丙烯" else 3) + (4 if case == "stress" else 0)]
                    last = values[DAYS[-1]]
                    require(last["opened"] == last["closed"] == int(prior["笔数"]), "PP_BASE_TRADES")
                    for key, col in (
                        ("net", "净额元"),
                        ("dd", "日末最大回撤元"),
                        ("fee", "手续费元"),
                        ("slip", "滑点元"),
                    ):
                        require(Decimal(prior[col]) * 100 == last[key], "PP_BASE_RESULT")
                cases[scope, case, x] = values
    # Drop every mark after the reference date, including the future exit commission.
    span = max(
        len(p["marks"])
        for v in hist
        for t in v["events"].values()
        for e in t.values()
        if e
        for k, p in e["paths"].items()
        if k in ("base", "delay") and isinstance(p, dict)
    )
    for end in ends[:-1]:
        right = bisect_right(DAYS, end)
        left = max(0, right - span + 1)
        known = hist[:left] + [open_row(hist[i], right - i, DAYS[right - 1]) for i in range(left, right)]
        for (scope, case, x), base in cases.items():
            test = run(known, [end], pp.SCOPES[scope], True, case, expanded=x)
            require(test[end] == base[end], "PP_FUTURE")
            n += 1
    with patch.object(pp, "STUDY_START", DAYS[0]):
        _, table, trace = pp.report(hist, ends)
    report = list(csv.DictReader(StringIO(table.decode("utf-8-sig"))))
    logs = list(csv.DictReader(StringIO(trace.decode("utf-8-sig"))))
    require(n == 2488 and len(report) == 2496, "PP_CENSUS")
    for t in logs:
        if t["适用限额元"]:
            cash = Decimal(t["检查前权益元"])
            amount = 1500 if t["规则"] == pp.PP and t["聚丙烯预算"] == "0.15%" else 1000
            expected = min(amount * 100, int(cash * amount / 10000))
            require(int(Decimal(t["适用限额元"]) * 100) == expected, "PP_CAP")
    # The final stub is Monday, not a completed week.
    publish(HERE / "pp-history.csv", table.replace("周五".encode(), "截至".encode(), 1), check)
    publish(HERE / "pp-signals.csv", trace.replace("周五".encode(), "截至".encode(), 1), check)
    print("historical PP checks", n, "summaries", len(report), "decisions", len(logs))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    audit(p.parse_args().check)
