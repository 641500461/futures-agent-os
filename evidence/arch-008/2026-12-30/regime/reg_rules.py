"""Frozen direction, entry regimes and filters. No outcome or account balance can enter a vote."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREV = HERE.parents[1] / "2026-12-29" / "slow"
sys.path.insert(0, str(PREV))

from slow_rules import (  # noqa:E402,F401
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
    throttle,
    weekly,
    contrast,
)


PLAN = read(HERE / "strategy.json")
RUNTIME = source.ROOT / ".runtime/arch008-20261230-regime"
GROUP = (CF, CU, PP)
TARGETS = (CF, PP)
SPECS = PLAN["rules"]
EXITS = PLAN["exits"]
CONTROL = {CF: "FL", CU: "CA", PP: "SA"}
SLOTS = PLAN["slots"]
ANCHOR = PLAN["anchors"]
NAMES_BY = {p: tuple(k for k, spec in SPECS.items() if spec["p"] == p) for p in TARGETS}
require(
    PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["funds"] * 100 == START
    and PLAN["budget_ppm"] == {**{p: TIERS[p] for p in GROUP}, "joint": CAP}
    and ANCHOR == {CF: "FL", PP: "AV", CU: "C05"}
    and list(GROUP) == PLAN["inputs"]["gather"] == PLAN["products"]
    and {p: len(names) for p, names in NAMES_BY.items()} == {CF: 8, PP: 8}
    and SLOTS == {"A": [600, 630]}
    and not any(PLAN[k] for k in ("order_authority", "change_weekly", "promotion_eligible")),
    "SCOPE",
)


def volatility(close, tr):
    require(len(close) == 61 and len(tr) == 60 and min(close) > 0 and sum(tr[-20:]) > 0, "LOOKBACK")
    recent = sum(tr[-14:])
    rank = sum(sum(tr[j - 14 : j]) * close[-1] < recent * close[j] for j in range(14, 60))
    a = 20 * sum(tr[-5:])
    b = sum(tr[-20:])
    return dict(rank=rank, level=int(rank > 30) - int(rank <= 15), expansion=int(a > 6 * b) - int(a < 4 * b))


def features(p, a, h, i, night, before, far, weekly_cf=None):
    stamp = source.market.minute(DAYS[i])
    raw = a.am
    require(
        p == a.p
        and len(h) == 61
        and [v[0] for v in h] == [source.market.minute(d) for d in DAYS[i - 61 : i]]
        and [v[0] - stamp for v in raw] == [540, 555, 570, 585]
        and all(v[0] < stamp + 540 for v in night)
        and len(before) == 4
        and before[-1][0] < stamp
        and min(v[6] for v in (*h, *raw)) > 0,
        "PREFIX",
    )
    c = [v[5] for v in h]
    tr = [max(x[5], y[3]) - min(x[5], y[4]) for x, y in zip(h[:-1], h[1:], strict=True)]
    require(sum(tr[-14:]) == a.tr14 > 0 and tuple(c) == a.closes and raw[-1][5] == a.ref, "ATR")
    if p == CU:
        return volatility(c, tr)

    last = c[-1]
    ref = a.ref
    lo, hi = min(r[4] for r in raw), max(r[3] for r in raw)
    top, bottom = max(r[3] for r in h[-20:]), min(r[4] for r in h[-20:])

    def direction(n):
        return sign(last - c[-1 - n])

    def reclaim(n):
        avg = sum(c[-n:])
        return int(n * lo <= avg < n * ref) - int(n * hi >= avg > n * ref)

    def crossed(n):
        return int(ref > max(r[3] for r in h[-n:])) - int(ref < min(r[4] for r in h[-n:]))

    z = dict(
        am=sign(ref - raw[0][2]),
        vs=sign(ref - last),
        trend=direction(20),
        d5=direction(5),
        d10=direction(10),
        r10=reclaim(10),
        narrow=int(5 * sum(tr[-5:]) <= sum(tr[-20:])),
        oi=sign(raw[-1][7] - h[-1][7]),
        active=int(sum(v[6] for v in raw) > sum(v[6] for v in before)),
        b1=crossed(1),
        b5=crossed(5),
        b10=crossed(10),
        lower=int(4 * (last - bottom) <= top - bottom),
    )
    if p == CF:
        ceil = max(v[3] for v in h[-21:-1])
        floor = min(v[4] for v in h[-21:-1])
        level = min(v[4] for v in h[-11:-1])
        rise = sum(c[-5:]) > sum(c[-10:-5])
        veto = last * 20 > sum(c[-20:]) and rise
        require(weekly_cf in (-1, 0, 1), "CHAIN_WEEK")
        z.update(
            week=weekly_cf,
            d40=direction(40),
            r20=reclaim(20),
            veto=int(veto or z["b5"] > 0),
            ma20=sign(sum(c[-20:]) - sum(c[-25:-5])),
            build=sign(h[-1][7] - h[-6][7]),
            trap=int(h[-1][3] > ceil >= last >= floor and h[-1][4] >= floor),
            bounce=int(c[-4] < c[-3] < c[-2] < last or 14 * (last - c[-6]) >= a.tr14),
            reject=int(last < level <= hi and ref < level),
        )
    else:
        require(
            p == PP and len(far) == 6 and all(u[0] == v[0] and v[6] > 0 for u, v in zip(h[-6:], far, strict=True)),
            "CURVE",
        )
        w = weekly(DAYS[i - 61 : i], c, DAYS[i])
        z.update(
            week=contrast(w, 4, 8),
            r5=reclaim(5),
            ma=contrast(c, 5, 20),
            night=sign(night[-1][5] - last) if night else 0,
            sweep=int(lo < min(v[4] for v in h[-5:])),
            curve=sign((last - far[-1][5]) - (c[-6] - far[0][5])),
        )
    return z


def vote(p, z):
    require(p in TARGETS and set(z.values()) <= {-1, 0, 1}, "FLAGS")
    if p == CF:
        down = z["am"] < 0
        values = (
            z["week"] < 0 and z["d40"] < 0 and down and z["r10"] < 0,
            z["trend"] < 0 and z["ma20"] < 0 and down and z["r20"] < 0,
            z["week"] < 0 and z["narrow"] and z["b10"] < 0,
            z["trap"] and down and z["vs"] < 0,
            z["trend"] < 0 and z["build"] > 0 and z["oi"] > 0 and z["b5"] < 0,
            z["d40"] < 0 and z["bounce"] and down and z["vs"] < 0,
            z["reject"] and down,
            z["d10"] < 0 and z["d40"] < 0 and z["lower"] and z["active"] and z["b1"] < 0,
        )
    else:
        up = z["am"] > 0
        values = (
            z["d5"] > 0 and z["trend"] > 0 and up and z["r5"] > 0,
            z["week"] > 0 and up and z["b10"] > 0,
            z["d10"] > 0 and z["night"] < 0 and up and z["vs"] > 0,
            up and z["active"] and z["oi"] > 0 and z["b1"] > 0,
            z["d5"] < 0 and z["sweep"] and up and z["vs"] > 0,
            z["curve"] > 0 and z["d5"] > 0 and up and z["r10"] > 0,
            z["trend"] < 0 and z["lower"] and z["oi"] < 0 and up and z["b1"] > 0,
            z["narrow"] and z["ma"] > 0 and up and z["b5"] > 0,
        )
    return {k: (-1 if p == CF else 1) for k, v in zip(NAMES_BY[p], values, strict=True) if v}
