"""Scalar second implementation for sample audits. No vectorized fills or production ratio helpers."""

from __future__ import annotations

from fractions import Fraction
from math import ceil
from datetime import date, timedelta
from riskbase import src, SLOTS, require


def price_rules(p, stamp):
    cfg = src.COSTS[p.upper()]["parameters"]
    step = Fraction(cfg["tick_size"]) * 100
    if p == "DCE.y" and stamp < "2026-04-10":
        step = 200
    return cfg, int(step)


def arithmetic(p, stamp, side, prior, bars, start, end, rule, reverse):
    """Keys in bars are minute numbers. Values are (open, high, low, close, volume, oi)."""
    cfg, tick = price_rules(p, stamp)
    multiplier = int(cfg["multiplier"])
    shock = 4 if p == "DCE.i" else 2
    last = [bars[m] for m in range(start - 15, start)]
    closes = last[-1][3]
    highest = max(a[1] for a in last)
    lowest = min(a[2] for a in last)
    to_edge = closes - lowest if side == 1 else highest - closes
    steps = max(4, 1 + to_edge // tick)
    wiggle = min((steps - 1) // 2, max(1, ceil(Fraction(highest - lowest, 4 * tick))))
    target = 2 * steps
    if not reverse and rule in {"gap", "snap", "lunch"}:
        target = min(target, side * (prior - closes) // tick)
    stop_px = closes - side * steps * tick
    limit_px = closes + side * target * tick

    def cost(f, value):
        term = cfg["fees"][f]
        rate = Fraction(term["value"])
        if term["basis"] == "CNY_PER_LOT":
            return ceil(rate * 100)
        require(term["basis"] == "NOTIONAL_RATE", "UNKNOWN_COST")
        return ceil(rate * value * multiplier)

    def charge(op, cl, ticks, orig=False):
        a = cost("open", op + side * ticks * tick)
        b = cost("close_today", cl - side * ticks * tick)
        c = cost("close_yesterday", cl - side * ticks * tick)
        return a + (b if orig else max(b, c))

    def result(op, cl):
        return multiplier * (side * (cl - op) - 4 * tick) - shock * charge(op, cl, 2)

    def required(x):
        amount = x + 2 * tick
        margin = ceil(Fraction(cfg["margin_long_rate" if side == 1 else "margin_short_rate"]) * amount * multiplier)
        return margin, margin + shock * cost("open", amount)

    far = closes + side * wiggle * tick
    gate = [-result(far, stop_px), result(far, limit_px), *required(closes + wiggle * tick), steps, wiggle, target]

    def execute(lag):
        for m in range(start, start + lag):
            if m not in bars:
                return "gap_before"
            o, h, lo, c, v, _ = bars[m]
            if v > 0 and (lo <= min(stop_px, limit_px) or h >= max(stop_px, limit_px)):
                return "expired"
        begin = start + lag
        if begin not in bars or not bars[begin][4]:
            return "no_print"
        px = bars[begin][0]
        if abs(px - closes) > wiggle * tick:
            return "band"
        jump = both = 0
        for minute in sorted(v for v in bars if begin <= v <= end + 2):
            o, h, lo, c, v, _ = bars[minute]
            if not v:
                continue
            if minute >= end:
                out, why = o, "time"
                break
            low, high = (lo, h) if side > 0 else (h, lo)
            loss = (low - stop_px) * side <= 0
            gain = (high - limit_px) * side >= 0
            if (o - stop_px) * side <= 0:
                out, why = o, "stop"
                jump = int(o != stop_px)
                break
            if (o - limit_px) * side >= 0:
                out, why = limit_px, "target"
                break
            if loss:
                out, why = stop_px, "stop"
                both = int(gain)
                break
            if gain:
                out, why = limit_px, "target"
                break
        else:
            return "no_exit"
        margin, need = required(px)
        return [
            minute - start,
            why,
            multiplier * side * (out - px),
            charge(px, out, 1),
            charge(px, out, 2),
            2 * tick * multiplier,
            jump,
            int(bars[begin][4] < 5 or v < 5),
            both,
            -result(px, stop_px),
            need,
            charge(px, out, 1, True),
            margin,
        ]

    return [gate, [execute(lag) for lag in (3, 5)] if gate[1] > 0 else []]


def units(a, b):
    q = Fraction(int(a) * 10000, int(b))
    return (1 if q >= 0 else -1) * int(abs(q) + Fraction(1, 2))


def bars_dict(arr):
    return {int(a[0]): tuple(int(x) for x in a[2:]) for a in arr}


def background(d, ds):
    q = [a for a in ds if a[0] < src.minute_id(d)][-21:]
    if len(q) != 21:
        return None
    tr = []
    for a, b in zip(q, q[1:]):
        tr.append(int(max(b[3] - b[4], abs(b[3] - a[5]), abs(b[4] - a[5]))))
    den = sum(tr[-14:])
    c = int(q[-1][5])
    end = d - timedelta(days=d.weekday())
    earlier = {date(1970, 1, 1) + timedelta(days=int(v[0]) // 1440): v for v in q if v[0] < src.minute_id(end)}
    sunday = max(earlier) + timedelta(days=6 - max(earlier).weekday())
    week = [v for day, v in earlier.items() if sunday - timedelta(days=6) <= day <= sunday]
    a, b, w = (units(14 * x, den) for x in (c - q[-6][5], c - q[-21][5], week[-1][5] - week[0][2]))
    vol = units(sum(tr[-5:]) * 4, sum(tr))
    bias = 0
    if b >= 10000 and (w > 0 or a > 0):
        bias = 1
    if b <= -10000 and (w < 0 or a < 0):
        bias = -1
    return [a, b, w, vol, bias, 1 if vol > 12000 else -1 if vol < 8500 else 0], c, den


def context_at(d, prev, rule, native5, native15, minutes, prior, atr):
    h, m = map(int, SLOTS[rule].split(":"))
    t = src.minute_id(prev if h == 22 else d, h, m)
    end = t
    if h == 9:
        n = src.minute_id(prev, 21)
        end = n + 60 if any(n <= i < src.minute_id(d, 9) for i in minutes) else src.minute_id(prev, 15)
    if h == 13:
        end = src.minute_id(d, 11, 30)
    quarters = [native15[i] for i in range(end - 60, end, 15)]
    hi = max(x[1] for x in quarters)
    lo = min(x[2] for x in quarters)
    hclose = quarters[-1][3]
    close = native15[t - 15][3]

    def move(x, y):
        return units(14 * (x - y), atr)

    return t, [
        move(close, minutes[t - 1][0]),
        move(close, native5[t - 5][0]),
        move(close, native15[t - 15][0]),
        move(hclose, quarters[0][0]),
        units(2 * hclose - hi - lo, max(1, hi - lo)),
        int(close > max(y[1] for y in quarters[:3])) - int(close < min(y[2] for y in quarters[:3])),
        move(native15[t - 15][0], prior),
        move(close, prior),
        move(hclose, prior),
    ]
