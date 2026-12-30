"""Follow-up to C05 with CF day and PP long signals. No fills or future bars enter a vote."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREV = HERE.parent / "standalone"
sys.path.insert(0, str(PREV))
import solo_rules as old  # noqa:E402

from solo_rules import (  # noqa:E402,F401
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
RUNTIME = source.ROOT / ".runtime/arch008-20261229-continuation"
GROUP = tuple(PLAN["products"])
SPECS = PLAN["rules"]
EXITS = PLAN["exits"]
SLOTS = PLAN["slots"]
TESTS = PLAN["statistics"]
CONTROL = {CF: "FL", CU: "CA", PP: "SA"}  # AV is a subset of SA. Replay the whole SA superset.
BY_PRODUCT = {p: tuple(k for k, v in SPECS.items() if v["p"] == p) for p in GROUP}
DAY_TIMES = (540, 555, 570, 585, 600, 630, 645, 660, 675, 810, 825, 840)

TIMES = {
    "A": (540, 555, 570, 585),
    "B": (540, 555, 570, 585, 600, 630),
    "D": (540, 555, 570, 585, 600, 630, 645, 660, 675),
}
CLOCKS = {CF: ("B", "D"), CU: ("A",), PP: ("A", "D")}
require(
    PLAN["dates"] == [DAYS[0], DAYS[-1]]
    and PLAN["funds"] * 100 == START
    and PLAN["budget_ppm"] == {**{p: TIERS[p] for p in GROUP}, "joint": CAP}
    and GROUP == (CF, CU, PP)
    and PLAN["anchors"] == {CF: "FL", CU: "C05", PP: "AV"}
    and len(SPECS) == 24
    and all(len(k) == 8 for k in BY_PRODUCT.values())
    and all(r["slot"] in CLOCKS[r["p"]] and r["style"] in EXITS for r in SPECS.values())
    and SLOTS == {"A": [600, 630], "B": [645, 660], "D": [690, 825]}
    and not any(PLAN[k] for k in ("promotion_eligible", "order_authority", "change_weekly")),
    "FROZEN",
)


def efficient(closes):
    prices = closes[-21:]
    require(len(prices) == 21, "ER_LENGTH")
    path = sum(abs(a - b) for a, b in zip(prices, prices[1:]))
    return bool(path and 4 * abs(prices[-1] - prices[0]) >= path)


def place(x, low, high):
    return int(x > high) - int(x < low)


def vwap_side(rows):
    return sign(sum((rows[-1][5] - r[5]) * r[6] for r in rows))


def features(a, b, h, week, previous, night, slot, rows, far):
    """No bar outside this decision prefix. All archived values are signs or flags."""
    stamp = a.am[0][0] - 540
    c = a.closes
    require(
        slot in CLOCKS[a.p]
        and tuple(r[0] - stamp for r in rows) == TIMES[slot]
        and tuple(rows[:4]) == a.am
        and min(r[6] for r in rows) > 0
        and all(r[0] < stamp + 540 for r in night)
        and len(h) == 61
        and c == tuple(v[5] for v in h)
        and h[-1][0] < stamp
        and len(previous) == len(rows)
        and previous[-1][0] < stamp
        and week in (-1, 0, 1),
        "PREFIX",
    )
    x = rows[-1][5]
    last = sign(x - rows[-1][2])
    y = c[-1]
    hi = max(v[3] for v in rows)
    lo = min(v[4] for v in rows)
    tr = [max(u[5], v[3]) - min(u[5], v[4]) for u, v in zip(h[-21:-1], h[-20:], strict=True)]
    require(sum(tr[-14:]) == a.tr14 > 0, "RANGE")
    ml, mh = min(v[4] for v in a.am), max(v[3] for v in a.am)
    yl, yh = h[-1][4], h[-1][3]
    z = dict(
        week=week,
        trend=sign(y - c[-21]),
        efficient=efficient(c),
        quiet=5 * sum(tr[-5:]) <= sum(tr),
        am=sign(a.ref - a.am[0][2]),
        last=last,
        change=sign(x - y),
        oi=sign(rows[-1][7] - a.prior_oi),
        through=place(x, ml, mh),
        volume=sum(v[6] for v in rows) > sum(v[6] for v in previous),
    )
    if a.p == CU:
        q = old.features(a, None, h, week, previous, night, rows)
        z.update(
            c05=old.vote(CU, "A", q).get("C05", 0), nightbreak=q["nightbreak"], average=sign(20 * y - sum(c[-20:]))
        )
    elif a.p == CF:

        def reject(bottom, top, low, u, close):
            return int(low < bottom < close and u <= top) - int(u > top > close and low >= bottom)

        if slot == "B":
            after = rows[4:]
            held = int(a.ref > yh and min(v[4] for v in after) <= yh <= min(v[5] for v in after))
            held -= int(a.ref < yl and max(v[3] for v in after) >= yl >= max(v[5] for v in after))
            z.update(
                fail=reject(yl, yh, ml, mh, a.ref),
                first=sign(2 * x - ml - mh),
                held=held,
                prior=sign(a.ref - y) if abs(a.ref - y) * 28 >= a.tr14 else 0,
                weighted=vwap_side(rows),
                from_side=vwap_side(rows[:-1]),
            )
        else:
            floor, cap = min(v[4] for v in h[-5:]), max(v[3] for v in h[-5:])
            z.update(
                surge=sum(v[6] for v in rows[5:]) > sum(v[6] for v in previous[5:]),
                push=sign(rows[-1][7] - a.am[-1][7]),
                flush=reject(floor, cap, lo, hi, x),
                edge=0 if hi == lo else int(4 * x >= 3 * hi + lo) - int(4 * x <= hi + 3 * lo),
                yesterday=place(x, yl, yh),
                early=sign(a.ref - y),
                weighted=vwap_side(rows),
            )
    else:
        require(a.p == PP and b is not None and len(b.closes) == 21, "PP_CURVE")
        u = b.closes[-1]
        spread = y - u
        ok = len(far) == len(rows) and all(v[6] > 0 for v in far) and [v[0] for v in far] == [v[0] for v in rows]
        z.update(
            ready=ok,
            slope=sign(spread - c[-6] + b.closes[-6]),
            basis=sign(spread),
            now=0,
            delta=0,
            far=0,
            relative=0,
            early=sign(a.ref - y),
            above=sign(5 * x - sum(c[-5:])),
            touch=bool(lo * 10 <= sum(c[-10:]) < x * 10),
            mid=sign(2 * x - hi - lo),
            level=sign(x - yh),
            peak=sign(x - max(v[3] for v in h[-10:])),
            top=sign(x - max(c[-5:])),
        )
        if ok:
            f = far[-1][5]
            z.update(now=sign(x - f), delta=sign(x - f - spread), far=sign(f - u), relative=sign(x * u - y * f))
        if slot == "A":
            require(ok and tuple(far) == b.am, "PP_FIRST")
    return z


def vote(p, slot, z):
    w, t, q, m, d, o = z["week"], z["trend"], z["last"], z["am"], z["change"], z["oi"]
    er = z["efficient"]
    if p == CU:
        side = z["c05"]
        tests = [er, side == w == z["average"], er or z["nightbreak"] == side, True, True, True, True, True]
        v = [side if b else 0 for b in tests]
    elif p == CF and slot == "B":
        v = [
            m if m == z["through"] and o > 0 and z["volume"] else 0,
            q if q == z["fail"] == z["first"] and o <= 0 else 0,
            q if q == w == z["held"] else 0,
            q if not er and q == -z["prior"] == z["weighted"] == -z["from_side"] else 0,
        ]
    elif p == CF:
        v = [
            q if q == z["through"] and z["surge"] and z["push"] > 0 else 0,
            q if q == z["flush"] == z["edge"] and o < 0 else 0,
            q if q == t == z["yesterday"] and z["quiet"] else 0,
            d if d == w == t == -m == z["weighted"] == -z["early"] else 0,
        ]
    elif p == PP and slot == "A":
        v = [
            int(z["ready"] and z["now"] == w == m == 1 and z["touch"] and z["slope"] >= 0),
            int(z["ready"] and z["basis"] <= 0 and z["now"] == d == z["above"] == 1),
            int(z["basis"] < 0 and z["slope"] > 0 and t < 0 and d == z["mid"] == 1 and o < 0),
            int(z["ready"] and d == z["relative"] == z["level"] == o == 1),
        ]
    else:
        require(p == PP and slot == "D", "VOTE")
        v = [
            int(z["ready"] and z["quiet"] and z["peak"] > 0 and z["delta"] >= 0 and o > 0),
            int(w == t == z["slope"] == z["through"] == d == 1),
            int(z["ready"] and d == z["far"] == q == 1 and z["early"] < 0 and z["slope"] >= 0),
            int(not er and z["top"] > 0 and z["volume"] and o > 0 and z["slope"] > 0),
        ]
    names = sorted(k for k in BY_PRODUCT[p] if SPECS[k]["slot"] == slot)
    return {key: side for key, side in zip(names, v, strict=True) if side}
