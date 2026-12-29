"""Actual loss tails and trade-count reliability on the identical missed/late calendars.

A diagnostic after seeing the primary results. This never selects a strategy or relaxes a budget.
"""

from __future__ import annotations
from collections import Counter
import argparse
from size_rules import DAYS, START, STARTS, YEARS, TIERS, HERE, build, require, read, publish, src
from size_challenge import MIXED, N, random_calendars, path_metrics, describe
from size_book import operate
from size_guard import MIXED as GUARD
from protect_labels import content

RUNS = (
    "old5.one",
    "base.one",
    "base.dynamic",
    "base.reserve",
    "flow.dynamic",
    "end.dynamic",
    "base.two",
    "end.two",
    "base.three",
    "end.three",
)
REF = ("old5.one", "base.dynamic")
OUT = HERE / "exposure.json.gz"


def review(orders):
    """At each opening take every still occupied order's eventual loss; allow no profit offset."""
    live = []
    breaches = []
    overlaps = []
    sites = 0
    extra = 0
    largest = 0
    for t in orders:
        live = [v for v in live if v.end >= t.begin]
        live.append(t)
        available = min(t.before, START)
        require(t.cap == TIERS[t.signal.p] * available // 1_000_000, "MARKED_CAP")
        limit = available // 200
        require(sum(a.risk for a in live) <= limit and sum(a.reserve for a in live) <= t.before, "BASKET")
        loss = -t.priced.net
        if loss > t.risk:
            extra += 1
        if loss > t.cap:
            breaches.append((DAYS[t.signal.i], t.signal.p))
        worst = sum(max(-a.priced.net, 0) for a in live)
        if worst > limit and (not overlaps or overlaps[-1] != t.signal.i):
            overlaps.append(t.signal.i)
        largest = max(largest, worst)
        sites += 1
    require(sites == len(orders), "COVER")
    return breaches, overlaps, extra, largest


def run(check=False):
    panel = build()
    base = read(MIXED)
    added = read(GUARD)
    calendars = list(random_calendars())
    pace = src.Pacer()
    out = {}
    table = []
    for start in STARTS:
        y = str(start)
        years = len([q for q in YEARS if q >= start])
        obs = {**base[y], **added[y]}
        summary = out[y] = {}
        for name in RUNS:
            count = Counter(dict(near=0, at_least=0, any_breach=0, any_cohort=0, exceed_count=0))
            dates = Counter()
            worst = []
            for j, regime in enumerate(calendars):
                b = operate(panel, name, "stress", start, mix=regime, audit=False)
                result = path_metrics(b)
                require(result == obs[name]["paths"][j], "MATCH_MIXTURE")
                bad, joint, over, loss = review(b.orders)
                dates.update(" ".join(k) for k in bad)
                worst.append(loss)
                count.update(
                    near=int(45 * years <= len(b.orders) <= 55 * years),
                    at_least=int(len(b.orders) >= 50 * years),
                    any_breach=int(bool(bad)),
                    any_cohort=int(bool(joint)),
                    exceed_count=over,
                )
                if j % 48 == 0:
                    pace.pace()
            control = list(dict.fromkeys([*REF, "base." + name.split(".")[-1]]))
            matched = {
                ref: describe([a[0] - z[0] for a, z in zip(obs[name]["paths"], obs[ref]["paths"], strict=True)])
                for ref in control
                if ref != name
            }
            summary[name] = dict(count=count, events=dates, largest=describe(worst), effects=matched)
            require(len(worst) == N and count["any_cohort"] <= N, "COUNTS")
            table.append(
                {
                    "起点": y,
                    "账户": name,
                    "日历数": N,
                    "年均45至55笔次数": count["near"],
                    "年均至少50笔次数": count["at_least"],
                    "至少一次实际超品种上限的日历数": count["any_breach"],
                    "至少一次实际超组合预算的日历数": count["any_cohort"],
                    "最大同批亏损元": f"{max(worst) / 100:.2f}",
                    "超过原五品种单仓净利的日历数": matched.get("old5.one", {}).get("positive"),
                    "超过动态核心净利的日历数": matched.get("base.dynamic", {}).get("positive"),
                    "超过同仓位算法核心净利的日历数": matched.get("base." + name.split(".")[-1], {}).get("positive"),
                }
            )
            print("Mixed exposure", start, name, count["any_breach"], count["any_cohort"], flush=True)
    publish(OUT, out, check)
    publish(HERE / "exposure.csv", content(table), check)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--check", action="store_true")
    run(cli.parse_args().check)
