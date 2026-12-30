"""Compute structural factors from completed, same-delivery data. No outcome or execution-day slice."""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from statistics import fmean

from swing_base import require, src
from swing_rules import sign


@lru_cache(maxsize=3000)
def week_key(minute):
    return (src.EPOCH + timedelta(days=int(minute) // 1440)).isocalendar()[:2]


def crossing(low, high, close, bottom, top):
    """Direction of rejection. A bar that runs both sides is deliberately ambiguous."""
    lo = low < bottom and close > bottom
    hi = high > top and close < top
    return int(lo and not hi) - int(hi and not lo)


def indicators(trading_date, history, last_session, micro):
    """Rows are time, provider id, O,H,L,C in fen, volume and closing OI. All earlier than the cutoff."""
    d = date.fromisoformat(trading_date)
    stamp = src.minute_id(d)
    require(len(history) == 61 and history[-1][0] < stamp, "DAILY_CUTOFF")
    before = history[-1][0]
    require(len(last_session) >= 4 and last_session[-1][0] == before + 885, "INTRADAY_CUTOFF")
    require([b[0] for b in last_session[-4:]] == [before + i for i in (840, 855, 870, 885)], "LAST_HOUR")
    require(min(row[6] for row in last_session[-4:]) > 0 and micro is not None, "UNUSABLE_LAST_HOUR")
    cl = [r[5] for r in history]
    tr = [max(v[3], u[5]) - min(v[4], u[5]) for u, v in zip(history, history[1:])]
    c = cl[-1]
    _, _, o, h, low, _, v, oi = history[-1]
    den = sum(tr[-14:])
    require(den > 0 and min(v, h - low + 1) > 0 and sum(tr[-21:-1]) > 0, "ATR")

    def units(a):
        return round(14 * a / den, 4)

    def location(price, lo, hi):
        return round((price * 2 - lo - hi) / max(1, hi - lo), 4)

    def direction(n):
        dist = cl[-1] - cl[-n - 1]
        total = sum(abs(x - y) for x, y in zip(cl[-n:], cl[-n - 1 : -1], strict=True))
        return round(dist / max(total, 1), 4)

    groups = {}
    for row in history:
        key = week_key(row[0])
        if key < d.isocalendar()[:2]:
            groups.setdefault(key, []).append(row)
    require(len(groups) >= 10, "NEED_WEEKS")
    weeks = list(groups.values())
    w = weeks[-1]
    # A retest always references a week fully finished *before* yesterday's bar.
    ref = weeks[-2] if w[-1][0] == before else w
    wh = max(z[3] for z in w)
    wl = min(z[4] for z in w)
    last8 = [g[-1][5] for g in weeks[-8:]]
    ma = {k: fmean(cl[-k:]) for k in (8, 20, 24, 55)}
    prior_h = max(r[3] for r in history[-11:-1])
    prior_l = min(r[4] for r in history[-11:-1])
    late = last_session[-6:]
    avg = sum(r[5] * r[6] for r in late) / sum(r[6] for r in late)
    require(c == last_session[-1][5], "PRIOR_CLOSE")
    out = {f"d{k}": units(c - cl[-1 - k]) for k in (3, 5, 10, 20, 60)}
    out.update(
        fast=units(ma[8] - ma[24]),
        slow=units(ma[24] - ma[55]),
        level55=units(c - ma[55]),
        level24=units(c - ma[24]),
        mid=units(c - ma[20]),
        weekly=units(fmean(last8[-4:]) - fmean(last8)),
        week=units(w[-1][5] - w[0][2]),
        wpos=location(w[-1][5], wl, wh),
        touch8=sign(c - ma[8]) if low <= ma[8] <= h else 0,
        body=units(c - o),
        range=units(h - low),
        loc=location(c, low, h),
        eff=direction(10),
        rsi=direction(3),
        channel=location(c, min(r[4] for r in history[-20:]), max(r[3] for r in history[-20:])),
        prior_rel=round(4 * sum(tr[-6:-1]) / sum(tr[-21:-1]), 4),
        rel=round(4 * sum(tr[-5:]) / sum(tr[-20:]), 4),
        vol=round(10 * v / max(sum(t[6] for t in history[-11:-1]), 1), 4),
        oi=round((oi - history[-6][7]) / max(history[-6][7], 1), 4),
        break10=int(c > prior_h) - int(c < prior_l),
        failed=crossing(low, h, c, prior_l, prior_h),
        retake=crossing(low, h, c, min(r[4] for r in ref), max(r[3] for r in ref)),
        wick=round((min(o, c) - low - (h - max(o, c))) / max(h - low, 1), 4),
        hour=units(c - late[-4][2]),
        q15=units(c - late[-1][2]),
        vw=units(c - avg),
        m1=micro[0],
        m5=micro[1],
    )
    return out, den, c
