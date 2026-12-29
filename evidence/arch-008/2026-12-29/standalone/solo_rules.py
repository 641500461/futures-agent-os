"""Prespecified independent CF, CU and PP decisions. No fills or future bars enter a vote."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "complement"))

from comp_rules import (  # noqa:E402,F401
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
RUNTIME = source.ROOT / ".runtime/arch008-20261229-standalone"
GROUP = tuple(PLAN["products"])
SPECS = PLAN["rules"]
EXITS = PLAN["exits"]
SLOTS = PLAN["slots"]
TESTS = PLAN["statistics"]
CONTROL = {CF: "FL", CU: "CA", PP: "SA"}  # AV is a subset of SA. Replay the whole SA superset.
BY_PRODUCT = {p: tuple(k for k, v in SPECS.items() if v["p"] == p) for p in GROUP}
DAY_TIMES = (540, 555, 570, 585, 600, 630, 645, 660, 675, 810, 825, 840)
require(
    PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["funds"] * 100 == START
    and PLAN["budget_ppm"] == {**{p: TIERS[p] for p in GROUP}, "joint": CAP}
    and GROUP == (CF, CU, PP)
    and PLAN["reference"] == {p: CORE[p] for p in GROUP}
    and all(len(keys) == 10 for keys in BY_PRODUCT.values())
    and len(SPECS) == 30
    and all(a["slot"] in SLOTS and a["style"] in EXITS for a in SPECS.values())
    and SLOTS == {"A": [600, 630], "L": [855, 870]}
    and not any(PLAN[k] for k in ("promotion_eligible", "order_authority", "change_weekly")),
    "DESIGN",
)


def features(a, b, h, week, previous_am, night, rows):
    """For one completed prefix only. Keep ordinal events, never OHLC or contract prices."""
    stamp = a.am[0][0] - 540
    count = len(rows)
    require(
        count in (4, 12)
        and tuple(r[0] - stamp for r in rows) == DAY_TIMES[:count]
        and all(r[6] > 0 for r in rows)
        and tuple(rows[:4]) == a.am
        and all(r[0] < stamp + 540 for r in night)
        and len(h) == 61
        and h[-1][0] < stamp
        and len(previous_am) == 4
        and previous_am[-1][0] < stamp,
        "CUTOFF",
    )
    c = a.closes
    y = c[-1]
    close = rows[-1][5]
    low = min(v[4] for v in rows)
    high = max(v[3] for v in rows)
    yl, yh = h[-1][4], h[-1][3]
    mean5 = sum(c[-5:])
    mean10 = sum(c[-10:])
    m = close - y
    tr = [max(u[5], v[3]) - min(u[5], v[4]) for u, v in zip(h[-21:-1], h[-20:], strict=True)]
    require(sum(tr[-14:]) == a.tr14 > 0 and c == tuple(r[5] for r in h), "HISTORY")

    def outside(bottom, top):
        return int(close > top) - int(close < bottom)

    def reject(bottom, top):
        return int(low < bottom < close and high <= top) - int(high > top > close and low >= bottom)

    def touch(total, n):
        return int(n * low <= total < n * close) - int(n * high >= total > n * close)

    def reach(delta, hundredths):
        return sign(delta) if 1400 * abs(delta) >= hundredths * a.tr14 else 0

    def extreme(n):
        return min(v[4] for v in h[-n:]), max(v[3] for v in h[-n:])

    z = dict(
        week=week,
        trend=sign(y - c[-21]),
        oi=sign(rows[-1][7] - a.prior_oi),
        am=sign(a.ref - a.am[0][2]),
        last=sign(close - rows[-1][2]),
        change=sign(m),
        volume=sum(r[6] for r in a.am) > sum(r[6] for r in previous_am),
        quiet=5 * sum(tr[-5:]) <= sum(tr),
        day=outside(yl, yh),
        five=outside(*extreme(5)),
        edge=0 if high == low else int(4 * close >= 3 * high + low) - int(4 * close <= high + 3 * low),
        cross5=touch(mean5, 5),
    )
    if count == 4:
        z.update(
            move3=sign(y - c[-4]),
            move60=sign(y - c[-61]),
            ma5=sign(close * 5 - mean5),
            ten=outside(*extreme(10)),
            fail5=reject(*extreme(5)),
            night=0,
            jump40=0,
            jump25=0,
            jump50=0,
            midpoint=0,
            half=0,
            sweep=0,
            nightbreak=0,
            held_low=False,
        )
        if night:
            n = night[-1][5]
            nl, nh = min(v[4] for v in night), max(v[3] for v in night)
            z.update(
                night=sign(n - y),
                jump40=reach(n - y, 40),
                jump25=reach(n - y, 25),
                jump50=sign(n - y) if abs(n - y) * 28 > a.tr14 else 0,
                midpoint=sign(2 * close - nl - nh),
                half=sign(y - n) if (2 * close - n - y) * sign(y - n) >= 0 else 0,
                sweep=reject(nl, nh),
                nightbreak=outside(nl, nh),
                held_low=nl >= yl,
            )
    else:
        remainder = rows[4:]
        retest = int(a.ref > yh and min(v[4] for v in remainder) <= yh and min(v[5] for v in remainder) >= yh)
        retest -= int(a.ref < yl and max(v[3] for v in remainder) >= yl and max(v[5] for v in remainder) <= yl)
        z.update(
            build=sign(a.prior_oi - h[-6][7]),
            twenty=outside(min(c[-20:]), max(c[-20:])),
            tenclose=outside(min(c[-10:]), max(c[-10:])),
            ma=sign(4 * mean5 - sum(c[-20:])),
            cross10=touch(mean10, 10),
            fail=reject(yl, yh),
            down_up=bool(low < yl < close),
            after=sign(close - rows[9][2]),
            move75=reach(m, 75),
            move100=reach(m, 100),
            ambreak=outside(min(v[4] for v in a.am), max(v[3] for v in a.am)),
            retest=retest,
            night=sign(night[-1][5] - y) if night else 0,
            jump25=reach(night[-1][5] - y, 25) if night else 0,
        )
    if a.p == PP:
        require(
            b is not None and len(b.closes) == 21 and tuple(v[0] for v in b.am) == tuple(v[0] for v in a.am), "PP_LATER"
        )
        diff = [u - v for u, v in zip(c[-21:], b.closes, strict=True)]
        prev = diff[-1]
        now = a.ref - b.ref
        ordered = sorted(diff[-20:])
        z.update(
            curve=sign(prev),
            slope=sign(prev - diff[-6]),
            spread=sign(now),
            tail=int(prev <= ordered[2]) - int(prev >= ordered[-3]),
            relief=sign(now - prev),
            near=sign(a.ref - y),
            far=sign(b.ref - b.closes[-1]),
        )
    return z


def vote(p, slot, z):
    """A common sign of zero is neutral, including when no night session exists."""
    w, t, o, m, q, j = z["week"], z["trend"], z["oi"], z["am"], z["last"], z["change"]
    day, edge, quiet = z["day"], z["edge"], z["quiet"]
    if p == CF and slot == "A":
        sides = [
            w if w == z["ten"] and o > 0 and z["volume"] else 0,
            w if w == t == -z["move3"] == z["ma5"] == m else 0,
            q if q == z["fail5"] and o <= 0 else 0,
            day if quiet and day == edge else 0,
            q if q == -z["jump50"] == z["midpoint"] == m else 0,
        ]
    elif p == CF:
        sides = [
            w if z["build"] > 0 and w == z["twenty"] == z["after"] else 0,
            edge if edge == z["fail"] == z["after"] and o <= 0 else 0,
            day if day == m == z["after"] and o > 0 else 0,
            q if o <= 0 and q == -z["move75"] else 0,
            t if t == z["ma"] == z["cross10"] == z["after"] else 0,
        ]
    elif p == CU and slot == "A":
        sides = [
            w if w == z["jump25"] == z["nightbreak"] == m else 0,
            q if q == -z["jump40"] == z["half"] == m else 0,
            q if q == z["sweep"] == z["midpoint"] else 0,
            z["five"] if quiet and o > 0 and z["volume"] else 0,
            t if t == z["move60"] == -z["night"] == j == m else 0,
        ]
    elif p == CU:
        sides = [
            edge if edge == z["night"] == z["ambreak"] == z["after"] == j else 0,
            j if j == -z["jump25"] == z["after"] == edge else 0,
            z["after"] if o < 0 and z["after"] == -z["move100"] else 0,
            z["after"] if z["retest"] == z["after"] else 0,
            t if t == w == z["tenclose"] and o > 0 else 0,
        ]
    elif p == PP and slot == "A":
        slope, basis = z["slope"], z["spread"]
        sides = [
            -int(basis == slope == t == z["cross5"] == -1),
            int(basis < 0 and slope == day == 1 and o > 0),
            int(basis == w == z["cross5"] == 1 and slope >= 0),
            m if m == z["tail"] == z["relief"] == j else 0,
            -int(z["night"] == m == day == -1 and min(basis, slope) < 0 and z["held_low"]),
        ]
    else:
        require(p == PP, "UNIVERSE")
        slope = z["slope"]
        sides = [
            -int(min(slope, z["curve"]) < 0 and z["tenclose"] == t == -1 and z["after"] < 0),
            int(w < 0 and z["down_up"] and o < 0 and q > 0 and slope > 0),
            slope if slope == z["near"] == z["far"] == z["after"] == z["ambreak"] else 0,
            -int(slope == day == -1 and o > 0),
            slope if quiet and slope == z["five"] else 0,
        ]
    keys = sorted(k for k in BY_PRODUCT[p] if SPECS[k]["slot"] == slot)
    return {k: d for k, d in zip(keys, sides, strict=True) if d}
