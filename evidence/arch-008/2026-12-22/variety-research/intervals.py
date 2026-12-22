"""Local event study. Price integers are fen per unit. All cash figures are fen per lot."""

from __future__ import annotations
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import math
from typing import NamedTuple

import numpy as np
from sources import COSTS, minute_id, require

DELAYS = (3, 5)
SIDES = (1, -1)
DAY = (9 * 60, 10 * 60 + 15, 10 * 60 + 30, 11 * 60 + 30, 13 * 60 + 30, 15 * 60)
# Label => signal checkpoint, exit minute from the exchange date, risk category.
WITHIN = {
    "N": ("night", 1375),
    "ND": ("night", 895),
    "A": ("open", 685),
    "AD": ("open", 895),
    "B": ("hour", 895),
    "P": ("pm", 895),
}
OFFSETS = {"open": 555, "hour": 600, "pm": 825, "late": 885}
CROSS = ("ON", "SW")
OK = "ok"


def tick(p, d):
    """Tick on the exchange trading date, including the prior evening."""
    if p == "DCE.y" and d < date(2026, 4, 10):
        return 200
    if p == "SHFE.au" and d < date(2019, 12, 10):
        return 5
    return int(Decimal(COSTS[p.upper()]["parameters"]["tick_size"]) * 100)


def ratio(price, rule):
    typ, amount = rule
    return (price * amount + 99999) // 100000 if typ == "NOTIONAL_RATE" else amount


@lru_cache(maxsize=None)
def economics(p):
    cfg = COSTS[p.upper()]
    vals = cfg["parameters"]

    def parse(key):
        x = vals["fees"][key]
        require(x["basis"] in ("CNY_PER_LOT", "NOTIONAL_RATE"), "FEE_BASIS")
        amount = Decimal(x["value"]) * (100 if x["basis"] == "CNY_PER_LOT" else 100000)
        require(int(amount) == amount and amount >= 0, "FEE_PRECISION")
        return x["basis"], int(amount)

    return Costs(
        int(vals["multiplier"]),
        int(Decimal(cfg["cap"]) * 100),
        parse("open"),
        parse("close_today"),
        parse("close_yesterday"),
    )


@dataclass(frozen=True)
class Costs:
    mult: int
    cap: int
    start: tuple
    today: tuple
    old: tuple

    def fee(self, price, kind):
        return ratio(int(price) * self.mult, kind)

    def leg(self, price, step, side, opening, old=False):
        kind = self.start if opening else (self.old if old else self.today)
        sign = side if opening else -side
        return tuple(k * step * self.mult + self.fee(price + sign * k * step, kind) for k in (1, 2))

    def stop(self, entry, step, atr, mode):
        # Publish a deterministic distance before processing the first post-entry trade.
        if mode in CROSS:
            return max(3, math.ceil(atr * (1.4 if mode == "SW" else 0.9) / step)) * step
        max_price = entry + self.cap // self.mult + 2 * step
        reserve = 4 * step * self.mult + self.fee(max_price, self.start) + self.fee(max_price, self.today)
        room = (self.cap - reserve) // (step * self.mult)
        return min(room, math.ceil(0.6 * atr / step)) * step


def span(a, start, end):
    """Half-open source slice in local minutes. No carry-forward over phase breaks."""
    return a[a[:, 0].searchsorted(start) : a[:, 0].searchsorted(end)]


def prior(d, history, trading_days):
    """Only contiguous, already closed, single-contract daily bars. Strict preceding weeks."""
    seq = trading_days[-61:]
    require(seq and seq[-1] < d, "NON_CAUSAL_DAILY")
    q = history[history[:, 0] < minute_id(d)][-len(seq) :]
    if len(q) < 21:
        return None
    if [int(t) for t in q[:, 0]] != [minute_id(t) for t in seq[-len(q) :]]:
        return None
    ds = seq[-len(q) :]
    week = d - timedelta(days=d.weekday())
    # Use the last complete traded Monday-Sunday week even after a holiday week.
    last = max(i for i, x in enumerate(ds) if x < week)
    group = ds[last] - timedelta(days=ds[last].weekday())
    w = next(i for i, x in enumerate(ds) if x >= group)
    if w == 0 or q[w : last + 1, 6].sum() <= 0:
        return None
    hi, lo, cl = q[:, 3], q[:, 4], q[:, 5]
    tr = np.maximum(hi[1:], cl[:-1]) - np.minimum(lo[1:], cl[:-1])
    atr = float(tr[-14:].mean())
    if atr <= 0 or q[-1, 6] <= 0 or (q[-10:, 6] > 0).sum() < 8:
        return None
    c = int(cl[-1])

    def delta(a, b):
        return round((int(a) - int(b)) / atr, 4)

    def pos(a, h, low):
        return round((int(a) * 2 - int(h) - int(low)) / max(1, int(h) - int(low)), 4)

    r = {f"d{k}": delta(c, cl[-1 - k]) for k in (1, 3, 5, 10, 20)}
    if len(q) >= 61:
        r["d60"] = delta(c, cl[-61])
    r.update(
        week=delta(cl[last], q[w, 2]),
        wpos=pos(cl[last], hi[w : last + 1].max(), lo[w : last + 1].min()),
        body=delta(c, q[-1, 2]),
        loc=pos(c, hi[-1], lo[-1]),
        mid=round((c - cl[-20:].mean()) / atr, 4),
        rel=round(tr[-5:].mean() / max(1, tr.mean()), 4),
        prior_high=delta(c, hi[-21:-1].max()),
        prior_low=delta(c, lo[-21:-1].min()),
        channel=pos(c, hi[-20:].max(), lo[-20:].min()),
        vol=round(q[-1, 6] / max(1, q[-11:-1, 6].mean()), 4),
        oi=round((int(q[-1, 7]) - int(q[-6, 7])) / max(int(q[-6, 7]), 1), 4),
        dow=d.weekday(),
    )
    return atr, c, int(hi[-1]), int(lo[-1]), r, sha256(q.astype("<i8", copy=False).tobytes()).hexdigest()


def checkpoint(b, start, at, context):
    """Intraday features use only completed 1, 5 and 15 minute bars before at."""
    require((at - start) % 15 == 0 and at - start >= 15, "UNALIGNED_PHASE")
    a = span(b, start, at)
    # At 13:45 and 14:45 start is the afternoon restart. Holidays have no fabricated night.
    if (
        len(a) != at - start
        or a[-1, 6] <= 0
        or min(a[at - start - i : at - start - i + 5, 6].sum() for i in (15, 10, 5)) <= 0
    ):
        return None
    atr, c, hi, lo, _, _ = context
    last = int(a[-1, 5])
    tr = a[-15:]

    def change(x, y):
        return round((int(x) - int(y)) / atr, 4)

    def location(x, v):
        h, low = int(v[:, 3].max()), int(v[:, 4].min())
        return round((2 * x - h - low) / max(1, h - low), 4)

    def volw(v):
        return round((last - np.average(v[:, 5], weights=v[:, 6])) / atr, 4)

    m1, m5, m15 = (change(last, tr[-k, 2]) for k in (1, 5, 15))
    return dict(
        m1=m1,
        m5=m5,
        m15=m15,
        run=change(last, a[0, 2]),
        open15=change(a[14, 5], a[0, 2]),
        first5=change(tr[4, 5], tr[0, 2]),
        gap=change(a[0, 2], c),
        since=change(last, c),
        upper=change(last, hi),
        lower=change(last, lo),
        location=location(last, a),
        vw=volw(a),
        close15=location(last, tr),
        rng=change(tr[:, 3].max(), tr[:, 4].min()),
        accel=round(int(tr[-5:, 6].sum()) * 3 / int(tr[:, 6].sum()), 4),
        up5=sum(int(tr[i + 4, 5] > tr[i, 2]) for i in (0, 5, 10)),
        down5=sum(int(tr[i + 4, 5] < tr[i, 2]) for i in (0, 5, 10)),
    )


class Leg(NamedTuple):
    # No source prices. Costs include slippage and correctly sided fees, for one or two ticks.
    gross: int
    charge_in: int
    charge_out: int
    heavy_in: int
    heavy_out: int
    old_out: int
    old_heavy: int
    slip_in: int
    slip_out: int
    stopped: int
    gap: int
    early: int
    exit_lag: int
    worst: int
    budget: int
    thin: int


def minute_path(b, at, end, side, fee, step, step2, atr, mode, rollover):
    """Project a single path. Intervals at the time exit are open-only. Never ignore a failed exit."""
    require(at < end and side in SIDES, "BAD_PATH")
    window = span(b, at, end + 3)
    if not len(window) or window[0, 0] != at or window[0, 6] <= 0:
        return "unfilled"
    entry = int(window[0, 2])
    dist = fee.stop(entry, step, atr, mode)
    if dist < 3 * step:
        return "budget"
    stop = entry - side * dist
    require(stop > 0, "BAD_STOP")
    pre = window[: window[:, 0].searchsorted(end)]
    adverse = pre[:, 4 if side == 1 else 3]
    executable = pre[:, 6] > 0
    hit = np.flatnonzero(((adverse <= stop) if side == 1 else (adverse >= stop)) & executable)
    # On a tick-size change round a carried stop away from entry, if it is between grids.
    if step != step2 and mode in CROSS and stop % step2:
        adjusted = stop - side * ((side * stop) % step2)
        threshold = np.where(pre[:, 0] < rollover, stop, adjusted)
        hit = np.flatnonzero(((adverse <= threshold) if side == 1 else (adverse >= threshold)) & executable)
        if len(hit):
            stop = int(threshold[hit[0]])
    if len(hit):
        h = int(hit[0])
        out = pre[h]
        px = min(stop, int(out[2])) if side == 1 else max(stop, int(out[2]))
        lag = 0
        worst = min(0, side * (px - entry))
        gap = int(px != stop)
    else:
        trades = window[len(pre) :]
        available = trades[trades[:, 6] > 0]
        if not len(available):
            return "unresolved"
        out = available[0]
        px = int(out[2])
        lag = int(out[0] - end)
        worst = min(0, side * (px - entry), int((side * (adverse[executable] - entry)).min()))
        gap = 0
    early = bool(out[0] < rollover)
    step_exit = step if early else step2
    normal, heavy = fee.leg(entry, step, side, True)
    close, close2 = fee.leg(px, step_exit, side, False, not early)
    old, old2 = fee.leg(px, step_exit, side, False, True)
    budget = dist * fee.mult + heavy + fee.leg(entry - side * dist, step, side, False, mode in CROSS)[1]
    # Thin prints and gaps are diagnostics, never a retrospective veto.
    return Leg(
        (px - entry) * side * fee.mult,
        normal,
        close,
        heavy,
        close2,
        old,
        old2,
        step * fee.mult,
        step_exit * fee.mult,
        int(bool(len(hit))),
        gap,
        int(early),
        lag,
        worst * fee.mult,
        budget,
        int(min(window[0, 6], out[6]) < 5),
    )


def variants(b, origin, end, mode, p, d, prev, atr):
    across = mode in CROSS
    rollover = minute_id(prev, 20, 50) if across else minute_id(d, 16)
    step, step2 = tick(p, prev if across else d), tick(p, d)
    return [
        minute_path(
            b, origin + delay, end + (delay if across else 0), side, economics(p), step, step2, atr, mode, rollover
        )
        for delay in DELAYS
        for side in SIDES
    ]


def active_day(d, prev, p, s, bars, daily, past):
    """Produce derived features and same-trading-day counterfactuals for one contract."""
    day = minute_id(d)
    night = minute_id(prev, 21)
    b = span(bars, night, day + 900)
    require(len(b) > 0 and np.all(b[:, 2:6] % tick(p, d) == 0), "HISTORICAL_GRID")
    a = span(b, day + 540, day + 900)
    hours = tuple(int(len(span(a, day + i, day + j))) for i, j in zip(DAY[::2], DAY[1::2]))
    n = len(b) - len(a)
    require(a.shape[0] == sum(hours) and len(span(b, night, day + 540)) == n, "EXTRA_SESSION")
    prior_day = prior(d, daily, past)
    z = dict(
        contract=s,
        n=len(b),
        night=n,
        day=list(hours),
        step=tick(p, d),
        first=int(b[0, 1]),
        last=int(b[-1, 1]),
        audit=sha256(b.astype("<i8", copy=False).tobytes()).hexdigest(),
        x={},
        moves={},
    )
    if prior_day is None:
        return z
    atr, _, _, _, base, digest = prior_day
    z.update(higher=base, days_hash=digest)
    for key, at in {**{k: day + t for k, t in OFFSETS.items()}, "night": night + 15}.items():
        if key == "night" and p == "DCE.lh":
            continue
        start = night if key == "night" else day + (810 if key in ("pm", "late") else 540)
        v = checkpoint(b, start, at, prior_day)
        if v:
            z["x"][key] = v
    for label, (key, target) in WITHIN.items():
        if key not in z["x"]:
            continue
        origin = night + 15 if key == "night" else day + OFFSETS[key]
        end = (minute_id(prev) if label == "N" else day) + target
        z["moves"][label] = variants(b, origin, end, label, p, d, prev, atr)
    return z


def prior_position(d, prev, p, s, bars, daily, past):
    """Value yesterday's actual contract even after a main-contract change. Never splice prices."""
    before = prior(prev, daily, past[:-1])
    if before is None:
        return None
    b = span(bars, minute_id(prev, 14, 45), minute_id(d, 15))
    edge = minute_id(prev, 20, 50)
    require(
        np.all(b[b[:, 0] < edge, 2:6] % tick(p, prev) == 0) and np.all(b[b[:, 0] >= edge, 2:6] % tick(p, d) == 0),
        "CARRY_GRID",
    )
    result = dict(
        contract=s, audit=sha256(b.astype("<i8", copy=False).tobytes()).hexdigest(), n=len(b), days_hash=before[-1]
    )
    for mode, key in [("ON", "open"), ("SW", "late")]:
        result[mode] = variants(
            b, minute_id(prev) + OFFSETS["late"], minute_id(d) + OFFSETS[key], mode, p, d, prev, before[0]
        )
    return result
