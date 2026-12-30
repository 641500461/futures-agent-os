"""Cash restarts, date-aligned delay and miss mixtures, and counterfactual opportunity costs."""

from __future__ import annotations
from random import Random
from collections import Counter
from itertools import accumulate
import argparse
from quality_rules import (
    HERE,
    TIERS,
    DAYS,
    EXTRA,
    FOCUS,
    START,
    STARTS,
    YEARS,
    FIRST,
    PRODUCTS,
    BOTH,
    build,
    publish,
    src,
    require,
)
from quality_book import operate

OUTPUT = HERE / "stability.json.gz"
MIXED = HERE / "execution.json.gz"

N = EXTRA["mixes"]
WATCH = FOCUS
require(len(WATCH) == len(set(WATCH)), "FOCUS")


def path_metrics(b):
    value = peak = worst = 0
    for v in b.net:
        value += v
        if value > peak:
            peak = value
        worst = max(worst, peak - value)
    require(value == b.cash - START, "ACCOUNT")
    return [value, len(b.orders), worst, sum(t.quantity for t in b.orders)]


def random_calendars():
    rng = Random(EXTRA["seed"])
    miss = EXTRA["miss"]
    late = miss + (1 - miss) * EXTRA["late"]
    for _ in range(N):
        yield bytes(2 if (u := rng.random()) < miss else int(u < late) for _d in DAYS)


def describe(values):
    ordered = sorted(values)
    n = len(ordered)
    return dict(
        n=n,
        positive=sum(x > 0 for x in ordered),
        minimum=ordered[0],
        p05=ordered[(n - 1) // 20],
        median=ordered[(n - 1) // 2],
        p95=ordered[(n - 1) * 19 // 20],
        maximum=ordered[-1],
    )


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


def execution(x, pace, check, names=WATCH, path=MIXED):
    calendars = list(random_calendars())
    output = {}
    for year in STARTS:
        rows = output[str(year)] = {}
        for name in names:
            paths = []
            tails = Counter()
            sites = Counter()
            for j, mix in enumerate(calendars):
                b = operate(x, name, "stress", year, mix=mix, audit=False)
                breaches, overlaps, extra, largest = review(b.orders)
                tails.update(
                    breach_paths=int(bool(breaches)),
                    joint_paths=int(bool(overlaps)),
                    over_plan=extra,
                    total=len(b.orders),
                )
                sites.update(DAYS[i] for i in overlaps)
                paths.append([*path_metrics(b), len(breaches), len(overlaps), extra, largest])
                if j % 60 == 0:
                    pace.pace()
            rows[name] = dict(
                paths=paths,
                counts_tail=dict(tails),
                sites=dict(sites),
                net=describe([a[0] for a in paths]),
                counts=describe([a[1] for a in paths]),
                dd=describe([a[2] for a in paths]),
            )
            print("Mixed", year, name, len(paths), flush=True)
    publish(path, output, check)


def windows(size):
    return sorted(set(range(len(DAYS) - size, -1, -EXTRA["stride"])) | {0})


def stability(x, pace, check, names=WATCH, path=OUTPUT):
    result = {}
    for name in names:
        data = result[name] = {}
        for cost in BOTH:
            ref = operate(x, name, cost)
            cumulative = list(accumulate(ref.net, initial=0))
            yr = {}
            for y in YEARS:
                lo, hi = FIRST[y], FIRST.get(y + 1, len(DAYS))
                part = operate(x, name, cost, span=(lo, hi), audit=False)
                require(all(t.end < len(part.days) for t in part.orders), "YEAR_END")
                yr[str(y)] = path_metrics(part)
            moving = {}
            for width in EXTRA["windows"]:
                cases = []
                for i in windows(width):
                    fresh = operate(x, name, cost, span=(i, i + width), audit=False)
                    cases.append(
                        [
                            i,
                            *path_metrics(fresh),
                            cumulative[i + width] - cumulative[i],
                            sum(t.end >= width for t in fresh.orders),
                        ]
                    )
                moving[str(width)] = dict(
                    cases=cases, fresh=describe([a[1] for a in cases]), continuous=describe([a[5] for a in cases])
                )
                pace.pace()
            data[cost] = dict(year=yr, windows=moving)
        for y in STARTS:
            main = operate(x, name, "stress", y)
            absent = {}
            ticket = []
            for p in PRODUCTS:
                other = operate(x, name, "stress", y, exclude=p)
                require(all(p not in t.products for t in other.orders), "EXCLUDE")
                absent[p] = [*path_metrics(other), sum(t.priced.net for t in main.orders if p in t.products)]
            for j, t in enumerate(main.orders):
                key = t.signal.key
                other = operate(x, name, "stress", y, omit=key, audit=False)
                require(other.flow["miss"] == 1 and not any(r.signal.key == key for r in other.orders), "REPLAY")
                ticket.append([*key, t.priced.net, *path_metrics(other)])
                if j % 40 == 0:
                    pace.pace()
            data[str(y)] = dict(
                main=path_metrics(main),
                absent=absent,
                tickets=ticket,
                influence=describe([z[4] for z in ticket]) if ticket else None,
            )
        print("Rebooked", name, flush=True)
        pace.pace()
    publish(path, result, check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--part", choices=["all", "stability", "execution"], default="all")
    options = parser.parse_args()
    panel = build()
    pacer = src.Pacer()
    if options.part != "execution":
        stability(panel, pacer, options.check)
    if options.part != "stability":
        execution(panel, pacer, options.check)
