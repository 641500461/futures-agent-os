"""Frozen closed-bar rules. The turnover clock never looks at fills, account state or later prices."""

from __future__ import annotations

import sys
from datetime import date
from functools import lru_cache
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "continuation"
sys.path.insert(0, str(PREV))

from next_rules import (  # noqa:E402,F401
    DAYS,
    YEARS,
    STARTS,
    BOTH,
    FIRST,
    PRODUCTS,
    NAMES,
    CU,
    HOG,
    PP,
    CF,
    Y,
    CORE,
    TIERS,
    CAP,
    START,
    CASES,
    Signal,
    Terms,
    require,
    read,
    publish,
    src,
    prior,
    source,
    sign,
)

PLAN = read(HERE / "strategy.json")
RUNTIME = source.ROOT / ".runtime/arch008-20261229-slow"
GROUP = (CF, PP)
SPECS = PLAN["rules"]
EXITS = PLAN["exits"]
CONTROL = {CF: "FL", PP: "SA"}
SLOTS = PLAN["slots"]
ANCHOR = PLAN["anchors"]
NAMES_BY = {p: tuple(k for k, spec in SPECS.items() if spec["p"] == p) for p in GROUP}
require(
    PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["funds"] * 100 == START
    and PLAN["budget_ppm"] == {**{p: TIERS[p] for p in (*GROUP, CU)}, "joint": CAP}
    and ANCHOR == {CF: "FL", PP: "AV", CU: "C05"}
    and list(GROUP) == PLAN["inputs"]["gather"]
    and {p: len(names) for p, names in NAMES_BY.items()} == {CF: 8, PP: 8}
    and SLOTS == {"A": [600, 630]}
    and not any(PLAN[k] for k in ("order_authority", "change_weekly", "promotion_eligible")),
    "SCOPE",
)


@lru_cache(maxsize=1700)
def week(d):
    return date.fromisoformat(d).isocalendar()[:2]


def throttle(p, i, last):
    if last is None:
        return True
    require(i > last, "INTENT_ORDER")
    return i - last >= 10 if p == CF else week(DAYS[i]) != week(DAYS[last])


def weekly(days, levels, today):
    """The first supplied week is possibly partial, and today's week never counts."""
    require(len(days) == len(levels) and days[-1] < today, "CLOSED")
    values = {}
    ignore = None if days[0] == DAYS[0] else week(days[0])
    current = week(today)
    for d, v in zip(days, levels, strict=True):
        key = week(d)
        if key != current and key != ignore:
            values[key] = v
    return list(values.values())


def contrast(values, fast, slow):
    require(len(values) >= slow >= fast >= 1, "LOOKBACK")
    return sign(slow * sum(values[-fast:]) - fast * sum(values[-slow:]))


def features(p, a, h, days, chain, i, night, prior_am, far):
    # Only completed dates and the first four 15m bars cross this boundary.
    raw = a.am
    require(
        len(h) == 61 and len(raw) == 4 and len(prior_am) == 4 and days[-1] == DAYS[i - 1] and h[-1][0] < raw[0][0],
        "PREFIX",
    )
    w = weekly(days, chain, DAYS[i])
    valid = len(w) >= 12 if p == CF else len(w) >= 24 and len(chain) >= 121
    if not valid:
        return {"warm": 1}
    c = [v[5] for v in h]
    high, low, ref, opening = max(v[3] for v in raw), min(v[4] for v in raw), raw[-1][5], raw[0][2]
    fast = sign(ref - opening)
    tr = [max(x[5], y[3]) - min(x[5], y[4]) for x, y in zip(h[-21:-1], h[-20:], strict=True)]
    require(sum(tr[-14:]) == a.tr14 and ref == a.ref, "ATR")

    def crossed(n):
        return int(ref > max(r[3] for r in h[-n:])) - int(ref < min(r[4] for r in h[-n:]))

    def recover(n):
        center = sum(c[-n:])
        return int(low * n <= center < ref * n) - int(high * n >= center > ref * n)

    last = c[-1]
    values = dict(
        warm=0,
        am=fast,
        vs=sign(ref - last),
        trend=sign(last - c[-21]),
        d60=sign(last - c[-61]),
        narrow=int(5 * sum(tr[-5:]) < sum(tr)),
        build=sign(h[-1][7] - h[-6][7]),
        active=int(sum(r[6] for r in raw) > sum(r[6] for r in prior_am)),
        b10=crossed(10),
        week=contrast(w, 4, 12) if p == CF else contrast(w, 8, 24),
    )
    if p == CF:
        top, base = max(v[3] for v in h[-21:-1]), min(v[4] for v in h[-21:-1])
        top_old, base_old = top, base
        rejected_up = h[-1][3] > top >= last
        rejected_down = h[-1][4] < base <= last
        top, base = max(v[3] for v in h[-20:]), min(v[4] for v in h[-20:])
        path = sum(abs(x - y) for x, y in zip(c[-21:-1], c[-20:], strict=True))
        mean = sum(c[-20:])
        seq = [sign(c[j] - c[j - 1]) for j in (-3, -2, -1)]
        values.update(
            d40=sign(last - c[-41]),
            lastweek=contrast(w, 1, 4),
            r10=recover(10),
            r20=int(20 * last <= mean < 20 * ref) - int(20 * last >= mean > 20 * ref),
            b1=crossed(1),
            b20=crossed(20),
            oi=sign(raw[-1][7] - h[-1][7]),
            fake=0 if h[-1][3] > top_old and h[-1][4] < base_old else int(rejected_down) - int(rejected_up),
            edge=int(5 * (last - base) <= top - base) - int(5 * (top - last) <= top - base),
            range=int(not path or 4 * abs(last - c[-21]) < path),
            counter=-seq[0] if len(set(seq)) == 1 else 0,
        )
    else:
        require(
            p == PP and len(far) == 6 and all(u[0] == v[0] and v[6] > 0 for u, v in zip(h[-6:], far, strict=True)),
            "CURVE_CUTOFF",
        )
        spread = last - far[-1][5]
        values.update(
            half=sign(chain[-1] - chain[-121]),
            positive=sign(spread),
            slope=sign(spread - (c[-6] - far[0][5])),
            r20=recover(20),
            b40=crossed(40),
            above=contrast(c, 1, 60),
            d5=sign(last - c[-6]),
            low=int(low <= h[-1][4]),
            turn=int(last > c[-21] and c[-2] <= c[-22]),
            night=sign(night[-1][5] - last) if night else 0,
        )
    return values


def vote(p, z):
    require(set(z.values()) <= {-1, 0, 1}, "DISCRETE")
    if z["warm"]:
        return {}

    def same(*keys):
        sides = {z[key] for key in keys}
        return sides.pop() if len(sides) == 1 else 0

    if p == CF:
        values = (
            same("week", "d40", "am", "r10"),
            same("lastweek", "trend", "r20", "am"),
            z["narrow"] * same("week", "b10"),
            int(z["build"] > 0) * z["active"] * same("trend", "b20"),
            same("fake", "am", "vs"),
            z["range"] * same("edge", "am", "vs"),
            same("week", "d40", "counter", "am", "vs"),
            int(z["build"] < 0 and z["oi"] > 0) * same("week", "trend", "d60", "am", "b1"),
        )
    else:
        require(p == PP, "PRODUCT")
        up = z["am"] > 0
        long_week = z["week"] > 0
        bull = z["half"] > 0
        values = (
            bull and long_week and up and z["r20"] > 0,
            bull and z["above"] > 0 and up and z["b40"] > 0,
            long_week and z["trend"] > 0 and z["narrow"] and up and z["b10"] > 0,
            bull and z["d60"] > 0 and z["positive"] > 0 and z["slope"] >= 0 and up and z["vs"] > 0,
            bull and long_week and z["d5"] < 0 and z["low"] and z["vs"] > 0,
            bull and long_week and z["turn"] and up,
            long_week and z["d60"] > 0 and z["build"] > 0 and up and z["b10"] > 0 and z["active"],
            bull and long_week and (z["positive"] > 0 or z["slope"] > 0) and z["night"] < 0 and up and z["vs"] > 0,
        )
    return {k: int(d) for k, d in zip(NAMES_BY[p], values, strict=True) if d}
