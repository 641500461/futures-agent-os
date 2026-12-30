"""Secondary skipped-proposal test. Never alters the primary classification or any scheduled policy."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from protect_rules import HERE, read, publish, require, src
from protect_eval import LEDGER, BOTH, STARTS, healthy
from protect_book import SPECS, Panel, operate, panel, summary
from protect_labels import CASES, meta, amount as money, content

OUTPUT = HERE / "skipped.json.gz"


def proposal_calendar(x, spec, year):
    dates = set()
    for p, k, tier in spec.rules:
        dates.update(i for i, menu in enumerate(x.signals[p]) if menu and k in menu and x.days[i][:4] >= str(year))
    return sorted(dates)


def mask(x, skip):
    """Delete a product-day before seat allocation. Existing marks and exits remain untouched."""
    t = dict(x.signals)
    for p, days in skip.items():
        seq = list(t[p])
        for i in days:
            seq[i] = None
        t[p] = tuple(seq)
    return Panel(x.days, t)


def selected(b, offset):
    winners = {}
    for t in b.orders:
        if t.priced.net > 0:
            y = b.days[t.begin][:4]
            cell = (-t.priced.net, t.begin + offset, t.products[0])
            winners[y] = min(cell, winners.get(y, cell))
    denied = defaultdict(set)
    for _, i, p in winners.values():
        denied[p].add(i)
    return winners, denied


def delivery(b):
    m = summary(b, True)
    excluded = m["best_year"]
    values = Counter()
    for t in b.orders:
        if b.days[t.begin][:4] != excluded:
            values[t.months[0]] += t.priced.net
    require(sum(values.values()) == m["after_year"], "DELIVERY_YEAR")
    removed = sorted((key for key in values if values[key] > 0), key=lambda s: (-values[s], s))[:3]
    return dict(best=excluded, dropped=removed, net=sum(values.values()) - sum(values[k] for k in removed))


def compact(b):
    m = summary(b)
    return dict(
        trades=m["trades"],
        net=m["net"],
        drawdown=m["dd"],
        annual=m["annual"],
        breaches=m["breach"],
        cohorts=m["cohort_over"],
        positive=m["net"] > 0,
        clean=m["net"] > 0 and healthy(m),
    )


def analyze(x, spec, y, c, target):
    b = operate(x, spec, c, first=y)
    require(summary(b, True) == target, "ORIGINAL_ACCOUNT")
    dates = proposal_calendar(x, spec, y)
    trials = []
    for i in range(10):
        skip = dates[i::10]
        altered = mask(x, {p: skip for p, _, _ in spec.rules})
        trials.append(dict(offset=i, removed=len(skip), **compact(operate(altered, spec, c, first=y))))
    require(sum(a["removed"] for a in trials) == len(dates), "SKIP_GRID")
    winners, exclusions = selected(b, len(x.days) - len(b.days))
    losing = operate(mask(x, exclusions), spec, c, first=y)
    yrs = {yr: min(t["annual"][yr] for t in trials) for yr in target["annual"]}
    return dict(
        signals=len(dates),
        observed=target["net"],
        trials=trials,
        minimum=min(v["net"] for v in trials),
        maximum=max(v["net"] for v in trials),
        minimum_annual=yrs,
        profitable=sum(v["positive"] for v in trials),
        clean=sum(v["clean"] for v in trials),
        all_years=sum(min(v["annual"].values()) > 0 for v in trials),
        removed=[[x.days[t], p, -cash] for cash, t, p in winners.values()],
        static=target["net"] + sum(item[0] for item in winners.values()),
        replayed=compact(losing),
        delivery=delivery(b),
    )


def run(check=False):
    x = panel()
    pace = src.Pacer()
    scores = read(LEDGER)
    out = {}
    rows = []
    for y in STARTS:
        sub = out[str(y)] = {}
        for (p, n), spec in SPECS.items():
            item = sub.setdefault(p, {})[n] = {}
            for c in BOTH:
                a = item[c] = analyze(x, spec, y, c, scores[str(y)]["accounts"][p][n][c])
                rows.append(
                    {
                        **meta(p, n),
                        "起点": y,
                        "成本": CASES[c],
                        "信号日": a["signals"],
                        "原净额元": money(a["observed"]),
                        "盈利起点数": a["profitable"],
                        "盈利无超限起点数": a["clean"],
                        "各年均正起点数": a["all_years"],
                        "漏单最差净额元": money(a["minimum"]),
                        "漏单最高净额元": money(a["maximum"]),
                        "所有年份及起点最差年度元": money(min(a["minimum_annual"].values())),
                        "每年去最大盈利直接扣减后元": money(a["static"]),
                        "每年去最大盈利重新回放元": money(a["replayed"]["net"]),
                        "去最佳年及另三张合约元": money(a["delivery"]["net"]),
                        "剔除合约": "、".join(a["delivery"]["dropped"]),
                    }
                )
            pace.pace()
        print("Skipped signals", y, len(sub), flush=True)
    publish(OUTPUT, out, check)
    publish(HERE / "skipped.csv", content(rows), check)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    run(ap.parse_args().check)
