"""Reconcile stored signal inputs using explicit long and short conditions and calendar-day medians."""

from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median

from harvest import REFERENCE
from ledger import load
from riskbase import POOLS, require
from study import archive, packed


def alternative(rule, context, x, scale):
    one, five, quarter, hour, position, edge, gap, today, pre, relative = x
    trend = context.trend
    week = context.week
    short = context.d5
    volatility = context.vol
    for direction in (+1, -1):

        def along(value):
            return value * direction

        if along(five) < 0 or 2 * along(one) + along(five) < 0:
            continue
        day = along(today)
        move = along(quarter)
        h = along(hour)
        if rule == "gap":
            hit = along(gap) <= -20 * scale and move > 0 and day < 0
            stable = trend != -direction and h >= -4000 and along(week) > -12000
        elif rule == "snap":
            hit = day <= -22 * scale and along(five) > 0 and move <= 0
            stable = volatility <= 12000 and trend != -direction and h >= -3500
        elif rule == "drive":
            hit = move >= 12 * scale and day > 0 and h >= 0
            stable = trend == direction and along(week) >= 0
        elif rule == "night":
            hit = h >= 17 * scale and move >= 0 and along(position) >= 3000
            stable = along(short) > 0 and trend != -direction
        elif rule == "relative":
            hit = relative is not None and along(relative) >= 150 * scale and h > 0 and move >= 0
            stable = (along(week) > 0 or along(short) > 0) and trend != -direction
        elif rule == "coil":
            hit = h >= 12 * scale and edge == direction and move > 0
            stable = volatility <= 10000 and trend != -direction
        elif rule == "fade":
            hit = h <= -18 * scale and along(five) > 0
            stable = volatility <= 12000 and trend != -direction
        elif rule == "resume":
            hit = h >= 9 * scale and move > 0 and day > 0
            stable = trend == direction and along(week) >= 0
        elif rule == "pull":
            hit = h >= 9 * scale and move <= 0 and along(five) > 0
            stable = trend == direction and along(week) >= 0
        elif rule == "lunch":
            hit = along(pre) <= -30 * scale and move > 0 and day < 0
            stable = volatility <= 12000 and trend != -direction
        else:
            raise ValueError("UNKNOWN_SLOT")
        if hit:
            return direction, stable
    return 0, False


def examine(series):
    data = load(series)
    values = defaultdict(dict)
    for p in REFERENCE:
        for d in data[p]:
            if d.back:
                values[d.date][p] = d.back.d20
    count = Counter()
    for p, days in data.items():
        for d, row in zip(days, series[p], strict=True):
            count["product_days"] += 1
            if not d.back:
                require(not row[6], "NO_CONTEXT")
                continue
            c = d.back
            t = 0
            if c.d20 >= 10000 and (c.d5 > 0 or c.week > 0):
                t = 1
            if c.d20 <= -10000 and (c.d5 < 0 or c.week < 0):
                t = -1
            vol = -1 if c.vol < 8500 else 1 if c.vol > 12000 else 0
            require((c.trend, c.volatility) == (t, vol), "REGIME")
            eligible = values[d.date]
            relative = int(c.d20 - median(eligible.values())) if p in REFERENCE and len(eligible) >= 6 else None
            count["prior_states"] += 1
            for rule, record in row[6].items():
                features = record[0]
                require(features[-1] == relative and rule in POOLS[p], "CROSS_MARKET")
                count["features"] += 1
                expected = tuple(alternative(rule, c, features, k) for k in (80, 100, 120))
                require(expected == d.events[rule].scores, "DIRECTION_OR_STATE")
                count["decisions"] += len(expected)
                if expected[1][0]:
                    count["raw"] += 1
                    count["filtered"] += int(expected[1][1])
    return dict(count)


def validate(group, summary):
    counts = examine(packed(archive(group))["series"])
    total = Counter()
    for v in summary["products"].values():
        total.update(v["all"]["metrics"]["base"]["stages"])
    require(counts["filtered"] == total["raw"] - total["veto"] and counts["raw"] == total["raw"], "GATE_TOTAL")
    require(counts["features"] == total["raw"] + total["silent"], "ALL_POINTS")
    return counts
