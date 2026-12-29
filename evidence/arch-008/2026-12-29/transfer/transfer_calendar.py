"""Choose from the training ledger alone. Retest each calendar year from flat without chaining winners."""

from __future__ import annotations

import argparse
from collections import Counter
from transfer_rules import (
    HERE,
    DAYS,
    YEARS,
    TIMES,
    CU,
    Y,
    PARENTS,
    COPPER,
    TARGET,
    TRIPLE,
    WITH_CU,
    WITHOUT_HOG,
    SPECS,
    with_copper,
    build,
    publish,
    require,
    src,
)
from protect_book import operate, summary
from protect_eval import aligned, healthy
from balance_calendar import bounded
from protect_labels import amount as money, content, CASES

OUTPUT = HERE / "calendar.json.gz"
COPPER_TESTS = tuple(k for k in COPPER if k != "CFS")
OIL_TESTS = (TARGET, TRIPLE, WITH_CU, WITHOUT_HOG)
CASES_BY_YEAR = ("base", *TIMES)
FOLDS = YEARS[2:]
SETS = [(CU, n, tuple(with_copper(n, k) for k in COPPER_TESTS)) for n in PARENTS] + [
    (Y, n.replace("YT", "YC"), (n,)) for n in OIL_TESTS
]
BOOKS = tuple(sorted({n for p, a, choices in SETS for n in (a, *choices)}))


def episode(changes):
    """Peak-to-trough of cumulative paired cash. Difference between account drawdowns is a different statistic."""
    peak = level = dd = 0
    for diff in changes:
        level += diff
        peak = max(level, peak)
        dd = max(dd, peak - level)
    return dd


def measure(a, b, market):
    record, changes = aligned(a, b)
    entry = Counter()
    for book, sign in ((a, -1), (b, 1)):
        for t in book.orders:
            entry[t.begin] += sign * t.priced.net
    net = record["delta"]
    dd = episode(changes)
    best = max(0, max(entry.values(), default=0))
    require(sum(entry.values()) == net and all(t.leg.through <= b.days[-1] for t in b.orders), "YEAR_END")
    return dict(
        **record,
        increment_dd=dd,
        score=net - dd,
        ex_best=net - best,
        fills=sum(market in t.products for t in b.orders),
        clean=healthy(summary(b)),
        before=a.metric["net"],
        after=b.metric["net"],
    )


def select(proposals):
    """Keep the unchanged parent when strict requirements are not collectively met."""
    approved = sorted(
        (n for n, v in proposals.items() if v["clean"] and v["fills"] >= 10), key=lambda n: (-proposals[n]["score"], n)
    )
    passed = [
        n
        for n in approved
        if min(proposals[n]["annual"].values()) > 0 and proposals[n]["ex_best"] > 0 and proposals[n]["score"] > 0
    ]
    return dict(
        strict=passed[0] if passed else None,
        leader=approved[0] if approved else None,
        eligible=len(approved),
        passed=len(passed),
    )


def assess(chart, case):
    panel = {n: operate(chart, SPECS[n], case) for n in BOOKS}
    return {p + ":" + a: {n: measure(panel[a], panel[n], p) for n in choices} for p, a, choices in SETS}


def training(chart, year):
    require(all(d[:4] < str(year) for d in chart.days), "TRAINING_BOUNDARY")
    candidates = assess(chart, "stress")
    return candidates, {k: select(z) for k, z in candidates.items()}


def evaluate(check=False):
    x, _ = build()
    pace = src.Pacer()
    results = {}
    decisions = []
    details = []
    for year in FOLDS:
        i = next(t for t, d in enumerate(DAYS) if int(d[:4]) == year)
        j = next((t for t, d in enumerate(DAYS) if int(d[:4]) > year), len(DAYS))
        previous = bounded(x, 0, i)
        sample, picks = training(previous, year)
        pace.pace()
        test = bounded(x, i, j)
        require(test.days[0] > previous.days[-1] and all(d[:4] == str(year) for d in test.days), "FORWARD_BOUNDARY")
        scored = {}
        for c in CASES_BY_YEAR:
            scored[c] = assess(test, c)
            pace.pace()
        results[str(year)] = dict(
            training_end=previous.days[-1],
            start=test.days[0],
            end=test.days[-1],
            train=sample,
            picks=picks,
            test=scored,
        )
        for p, a, choices in SETS:
            key = p + ":" + a
            row = picks[key]
            info = {
                "改动": "沪铜" if p == CU else "豆油",
                "原账户": a,
                "训练止": previous.days[-1],
                "验证起": test.days[0],
                "验证止": test.days[-1],
            }
            for n in choices:
                m = sample[key][n]
                details.append(
                    {
                        **info,
                        "方案": n,
                        "品种成交": m["fills"],
                        "资金合规": m["clean"],
                        "最低年度增量元": money(min(m["annual"].values())),
                        "剔除最佳入场日后元": money(m["ex_best"]),
                        "训练增量元": money(m["delta"]),
                        "增量曲线回撤元": money(m["increment_dd"]),
                        "评分元": money(m["score"]),
                        "严格选中": row["strict"] == n,
                        "宽松选中": row["leader"] == n,
                        **{CASES[c] + "次年增量元": money(t[key][n]["delta"]) for c, t in scored.items()},
                    }
                )
            for mode in ("strict", "leader"):
                n = row[mode]
                decisions.append(
                    {
                        **info,
                        "规则": "严格" if mode == "strict" else "宽松",
                        "合规且满十笔": row["eligible"],
                        "符合严格条件": row["passed"],
                        "选择": n or a,
                        **{CASES[c] + "次年增量元": money(t[key][n]["delta"] if n else 0) for c, t in scored.items()},
                    }
                )
        print(
            "Following year",
            year,
            "strict changes",
            sum(bool(v["strict"]) for v in picks.values()),
            "loose changes",
            sum(bool(v["leader"]) for v in picks.values()),
            flush=True,
        )
    publish(OUTPUT, results, check)
    publish(HERE / "calendar.csv", content(decisions), check)
    publish(HERE / "calendar-panel.csv", content(details), check)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    evaluate(p.parse_args().check)
