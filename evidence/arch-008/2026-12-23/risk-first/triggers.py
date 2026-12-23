"""Signal generation receives only fully closed bars. Features are integer ten-thousandths of ATR."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from statistics import median
import numpy as np
from riskbase import src, old, require, SLOTS


def sign(x):
    return int(x > 0) - int(x < 0)


def scaled(a, b):
    # Round halves away from zero. Everything upstream is integer ticks or cents.
    a, b = int(a), int(b)
    require(b > 0, "NO_SCALE")
    return sign(a) * ((abs(a) * 20000 + b) // (2 * b))


@dataclass(frozen=True)
class Back:
    d5: int
    d20: int
    week: int
    vol: int
    trend: int
    volatility: int


@dataclass(frozen=True)
class Features:
    move1: int
    move5: int
    move15: int
    hour: int
    place: int
    edge: int
    opening: int
    since: int
    before: int
    relative: int | None


def history(d, daily, past):
    require(past and past[-1] < d, "FUTURE_DATE")
    q = daily[daily[:, 0] < src.minute_id(d)][-21:]
    if len(q) < 21 or list(q[:, 0]) != [src.minute_id(x) for x in past[-21:]]:
        return None
    if q[-1, 6] <= 0 or sum(q[-10:, 6] > 0) < 8:
        return None
    c = int(q[-1, 5])
    tr = np.maximum(q[1:, 3], q[:-1, 5]) - np.minimum(q[1:, 4], q[:-1, 5])
    total = int(tr.sum())
    atr14 = int(tr[-14:].sum())
    if atr14 <= 0 or total <= 0:
        return None
    # Complete ISO week preceding d, even across month/year changes and exchange holidays.
    keys = [x.isocalendar()[:2] for x in past[-21:]]
    active = d.isocalendar()[:2]
    last = next((k for k in reversed(keys) if k < active), None)
    if not last or keys[0] == last:
        return None
    week = q[[k == last for k in keys]]
    if not int(week[:, 6].sum()):
        return None

    def change(x, y):
        return scaled(14 * (int(x) - int(y)), atr14)

    d5, d20 = change(c, q[-6, 5]), change(c, q[0, 5])
    w = change(week[-1, 5], week[0, 2])
    v = scaled(4 * int(tr[-5:].sum()), total)
    trend = sign(d20) if abs(d20) >= 10000 and max(d20 * w, d20 * d5) > 0 else 0
    return Back(d5, d20, w, v, trend, int(v > 12000) - int(v < 8500)), c, atr14


def relative_strength(contexts):
    if len(contexts) < 6:
        return {p: None for p in contexts}
    center = median(v[0].d20 for v in contexts.values())
    return {p: int(v[0].d20 - center) for p, v in contexts.items()}


def slot(d, prev, code):
    label = SLOTS[code]
    h, m = map(int, label.split(":"))
    return src.minute_id(prev if label == "22:00" else d, h, m)


def complete(b, n):
    return len(b) == n and int(b[-1, 6]) > 0 and bool((b[:, 6].reshape(-1, 5).sum(1) > 0).all())


def features(d, prev, code, closed, context, relative):
    at = slot(d, prev, code)
    require(not len(closed) or closed[-1, 0] < at, "FUTURE_MINUTE")
    q = old.span(closed, at - 15, at)
    if not complete(q, 15):
        return None
    if SLOTS[code] == "09:15":
        # A missing last night is not a synthetic hour. Use the preceding afternoon
        # only when there was no night session at all.
        n = src.minute_id(prev, 21)
        night = old.span(closed, n, src.minute_id(d, 9))
        end = n + 60 if len(night) else src.minute_id(prev, 15)
    elif SLOTS[code] == "13:45":
        end = src.minute_id(d, 11, 30)
    else:
        end = at
    hour = old.span(closed, end - 60, end)
    if not complete(hour, 60):
        return None
    _, prior, atr14 = context

    def ch(x, y):
        return scaled(14 * (int(x) - int(y)), atr14)

    c = int(q[-1, 5])
    hi, lo = int(hour[:, 3].max()), int(hour[:, 4].min())
    close = int(hour[-1, 5])
    f = Features(
        ch(c, q[-1, 2]),
        ch(c, q[-5, 2]),
        ch(c, q[0, 2]),
        ch(close, hour[0, 2]),
        scaled(2 * close - hi - lo, max(1, hi - lo)),
        int(c > int(hour[:45, 3].max())) - int(c < int(hour[:45, 4].min())),
        ch(q[0, 2], prior),
        ch(c, prior),
        ch(close, prior),
        relative,
    )
    return f, q


def signal(rule, back, x, scale=100):
    """Return a raw direction and whether the day/week/regime filter agrees. No fill data allowed."""
    # Weak last-minute reversal is allowed only if that minute does not erase the 5m confirmation.
    m1, m5, m15 = x.move1, x.move5, x.move15

    def aligned(direction):
        return direction * m5 >= 0 and direction * m1 >= -(abs(m5) // 2)

    def level(value, threshold):
        return abs(value) * 100 >= threshold * scale

    def go(direction, condition, regime):
        if direction and condition and aligned(direction):
            return direction, bool(regime)
        return 0, False

    t = back.trend
    calm = back.volatility <= 0
    d = sign(x.hour)
    if rule == "gap":
        s = -sign(x.opening)
        return go(
            s,
            level(x.opening, 2000) and s * m15 > 0 and s * x.since < 0,
            s * t >= 0 and s * x.hour >= -4000 and s * back.week > -12000,
        )
    if rule == "snap":
        s = -sign(x.since)
        return go(s, level(x.since, 2200) and s * m5 > 0 and s * m15 <= 0, calm and s * t >= 0 and s * x.hour >= -3500)
    if rule == "drive":
        s = sign(m15)
        return go(s, level(m15, 1200) and s * x.since > 0 and s * x.hour >= 0, s * t > 0 and s * back.week >= 0)
    if rule == "night":
        return go(d, level(x.hour, 1700) and d * m15 >= 0 and d * x.place >= 3000, d * back.d5 > 0 and d * t >= 0)
    if rule == "relative":
        if x.relative is None:
            return 0, False
        s = sign(x.relative)
        return go(
            s,
            level(x.relative, 15000) and s * x.hour > 0 and s * m15 >= 0,
            max(s * back.week, s * back.d5) > 0 and s * t >= 0,
        )
    if rule == "coil":
        return go(d, level(x.hour, 1200) and x.edge == d and d * m15 > 0, back.vol <= 10000 and d * t >= 0)
    if rule == "fade":
        return go(-d, level(x.hour, 1800) and d * m5 < 0, calm and d * t <= 0)
    if rule == "resume":
        return go(d, level(x.hour, 900) and d * m15 > 0 and d * x.since > 0, d * t > 0 and d * back.week >= 0)
    if rule == "pull":
        return go(d, level(x.hour, 900) and d * m15 <= 0 and d * m5 > 0, d * t > 0 and d * back.week >= 0)
    if rule == "lunch":
        s = -sign(x.before)
        return go(s, level(x.before, 3000) and s * m15 > 0 and s * x.since < 0, calm and s * t >= 0)
    raise ValueError("UNKNOWN_RULE")


def serialize(features):
    return list(asdict(features).values())
