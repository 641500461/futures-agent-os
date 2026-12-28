"""Fixed research arms. The decision reducer knows only completed bars and prior signs."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
PREV = HERE.parents[1] / "2026-12-27" / "focus"
sys.path.insert(0, str(PREV))
from focus_rules import source, CU, PP, HOG, curve_data  # noqa: E402
from spread_signals import sign, outside, profile, PEERS  # noqa: E402

ROOT, DAYS, YEARS = source.ROOT, source.DAYS, source.YEARS
PRODUCTS, NAMES = source.PRODUCTS, source.NAMES
prior, market, src = source.prior, source.market, source.src
require, read, publish = source.require, source.read, source.publish
WORK = ROOT / ".runtime" / "arch008-20261228-rotation"
PLAN = read(HERE / "strategy.json")
COMMON = tuple(PLAN["common"])
PRIMARY = PLAN["primary"]
EQUAL = PLAN["equal"]
TIERS = {p: PLAN["tiers"].get(p, EQUAL) for p in PRODUCTS}
HOLDOUT = tuple(p for p in PRODUCTS if p not in PRIMARY)
PROFILES = PLAN["profiles"]
SPEC = PLAN["special"]
META = PLAN["inference"]
AM = (540, 555, 570, 585)
AFTER = (600, 630, 645, 660, 675)
OPEN = (630, 645, 660, 675, 810, 825, 840, 855, 870, 885)
require(source.ROOT == HERE.parents[3] and PLAN["task"] == "ARCH-008" and PLAN["mode"] == "pure_script", "PROJECT")
require(tuple(PLAN["products"]) == PRODUCTS and (PLAN["first"], PLAN["last"]) == (DAYS[0], DAYS[-1]), "MARKETS")
require(
    set(HOLDOUT) == set(PROFILES)
    and set(PRIMARY) == set(SPEC) == {CU, HOG, PP}
    and PLAN["capital"] * 100 == prior.START,
    "SCOPE",
)
require(TIERS[CU] == EQUAL == 5000 and TIERS[PP] == 1500 and TIERS[HOG] == 10000, "TIER")
require(all(PROFILES[p][1] == PEERS[p][3] for p in HOLDOUT), "PROFILE")


def names(p):
    both = {**PLAN["common"], **SPEC.get(p, {})}
    if p in PROFILES:
        parent, tag, label = PROFILES[p]
        both["X"] = [label, both[parent][1], tag]
    return both


RULES = {p: names(p) for p in PRODUCTS}
PAIRS = {
    p: [*PLAN["pairs"], *(PLAN["additional_pairs"][p] if p in PRIMARY else [(PROFILES[p][0], "X")])] for p in PRODUCTS
}


def fixed(p):
    arms = [(k, TIERS[p]) for k in RULES[p]]
    if TIERS[p] != EQUAL:
        arms.extend((k, EQUAL) for k in COMMON)
    return arms


require(
    sum(len(fixed(p)) for p in PRODUCTS) == META["fixed"] and sum(map(len, PAIRS.values())) == META["pairs"], "TRIALS"
)


def entry(cut, delay=0):
    """Wait at least 15 wall minutes. Recess and lunch cannot be traded."""
    require(cut in (600, 615, 645, 660, 675, 690) and delay in (0, 1), "CLOCK")
    return next(OPEN[j + delay] for j, t in enumerate(OPEN) if t >= cut + 15)


def symbols(candles, level, side, tolerance):
    """Candle states on a signed axis. A missing quarter invalidates subsequent confirmations."""
    out = []
    for b in candles:
        if not b[6]:
            out.append("-")
            continue
        low = side * (b[4 if side > 0 else 3] - level)
        close = side * (b[5] - level)
        if close < -tolerance:
            out.append("!")
            continue
        # bit 0 = touched, bit 1 = outside, bit 2 = supportive close outside.
        out.append(str(int(low <= tolerance) + 2 * int(close > 0) + 4 * int(close > 0 and (b[5] - b[2]) * side > 0)))
    return "".join(out)


def confirmation(states, starts, broken):
    """The first break may not count as its own pullback. No read past a decisive close."""
    armed = False
    for state, t in zip(states, starts, strict=True):
        if state == "-":
            return None, "missing"
        if not broken:
            if state != "!" and int(state) & 2:
                broken = True
            continue
        if state == "!":
            return None, "invalid"
        armed |= bool(int(state) & 1)
        if armed and int(state) & 4:
            return t + 15, "confirmed"
    return None, "unrecovered" if armed else "untouched" if broken else "no_break"


def week_start(d, prev):
    return date.fromisoformat(d).isocalendar()[:2] != date.fromisoformat(prev).isocalendar()[:2]


def efficient(c):
    require(len(c) >= 21, "EFFICIENCY")
    path = sum(abs(v - u) for u, v in zip(c[-21:-1], c[-20:], strict=True))
    return bool(path and abs(c[-1] - c[-21]) * 10 >= 3 * path)


def observe(p, a, b, z, prev, post, day, yesterday):
    """Store signs, not quotes. Later quarter states are consumed in sequence only by the retest arms."""
    h = a.closes
    d = sign(z["am"])
    u = sign(z["am_net"])
    q = sign(z["q"])
    bump = d if d == sign(z["escape"]) and d * q >= 0 else 0
    u = u if q == u else 0
    move = h[-1] - h[-6]
    w = sign(z["weekly"])
    m = sign(z["d20"])
    info = dict(
        am=d,
        net=u,
        move20=m,
        week=w,
        strong=efficient(h),
        level=outside(a.ref, h[-20:]),
        swing=sign(move) if abs(move) * 14 >= a.tr14 else 0,
        first=week_start(day, yesterday),
        breakout=bump,
        narrow=bool(z["bw"] <= 12),
    )
    if bump:
        require([r[0] for r in post] == [market.minute(day, t) for t in AFTER], "RETEST_SEQUENCE")
        ref = prev[3 if bump == 1 else 4]
        tolerance = prior.ceil(a.tr14, 140 * a.step) * a.step
        info.update(pre=symbols(a.am, ref, bump, tolerance), post=symbols(post, ref, bump, tolerance))
    if p == PP:
        info["curve"] = curve_data(a, b) if b is not None else None
    if p == HOG:
        bottom, top = min(h[-20:]), max(h[-20:])
        info["failed"] = int(min(v[4] for v in a.am) < bottom < a.ref) - int(max(v[3] for v in a.am) > top > a.ref)
    if p in PROFILES:
        info["positive"] = [s for s in (-1, 1) if profile(PROFILES[p][1], z, s)]
    return info


def decide(p, z):
    """Return direction, cutoff minute, holding horizon. No return or price path argument."""
    rules = RULES[p]
    votes = {}

    def emit(key, side, when=600):
        if side:
            require(side in (-1, 1) and when is not None, "SIDE")
            votes[key] = (side, when, rules[key][1])

    d, b, u, m, w = (z[k] for k in ("am", "breakout", "net", "move20", "week"))
    direct = d and d == m == w
    if b:
        if z["narrow"]:
            emit("B0", b)
        when, _ = confirmation(z["post"], AFTER, True)
        if when:
            emit("B2", b, when)
            if z["narrow"]:
                emit("B1", b, when)
        if p == CU:
            emit("C0", b)
            early, _ = confirmation(z["pre"], AM, False)
            if early:
                emit("C1", b)
            if early or when:
                emit("C2", b, 600 if early else when)
                if z["narrow"]:
                    emit("C3", b, 600 if early else when)
    trend = u if z["level"] == u else 0
    revert = u if z["swing"] == -u else 0
    emit("T0", trend)
    emit("T1", trend if z["strong"] else revert)
    if z["first"] and direct:
        emit("L0", d)
    if p == HOG:
        emit("H0" if z["strong"] else "H1", trend if z["strong"] else revert)
        match = m == w and m != 0
        emit("H2", (trend if trend == m else 0) if match else revert)
        emit("H3", trend if z["strong"] else u if z["failed"] == u else 0)
    if p == PP:
        curve = z["curve"]
        if curve and direct and curve["level"] == d and d * curve["slope5"] >= 0:
            emit("P0", d)
            emit("P1", d)
            emit("P2" if curve["pos" if d == 1 else "neg"] >= 4 else "P4", d)
            if z["first"]:
                emit("P3", d)
            if curve["slope20"] == d:
                emit("P5", d)
    if p in PROFILES:
        choice = votes.get(PROFILES[p][0])
        if choice and choice[0] in z["positive"]:
            votes["X"] = choice
    return votes
