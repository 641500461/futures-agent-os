"""Secondary windows after each stage. No original candles, order path or SDK output persisted."""

from __future__ import annotations
import argparse
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from fractions import Fraction
from math import ceil

import numpy as np
from collect import canonical, chunks, read_panel
from intervals import DELAYS, SIDES, WITHIN, OFFSETS, Leg, active_day, prior_position, span, tick
from screening import report_path, authorize
from sources import (
    PRODUCTS,
    OUT,
    COSTS,
    SPLITS,
    calendar,
    connection,
    specs,
    read,
    bars,
    minute_id,
    require,
    save,
    scoped,
    log,
    Pacer,
)

# Chosen for two tick changes, a delayed night, resumption, ordinary days, rolls and recent history.
SAMPLE = {
    "fit": {
        "2019-12-10": ("SHFE.au", "SHFE.cu"),
        "2019-12-26": ("DCE.i", "SHFE.au"),
        "2020-05-07": ("CZCE.CF", "DCE.m"),
        "2023-05-24": PRODUCTS,
    },
    "check": {"2024-04-08": PRODUCTS},
    "test": {"2025-04-25": PRODUCTS, "2026-04-10": PRODUCTS},
    "seen": {"2026-12-17": PRODUCTS},
}


def compare_bars(a, native, length):
    """Reconstruct every aligned 5m/15m bar, including all zero-volume minutes."""
    require(len(a) == length * len(native) and len(native) > 0, "NATIVE_COUNT")
    groups = a.reshape(len(native), length, 8)
    require(np.all(groups[:, 0, 0] == native[:, 0]) and np.all(np.diff(groups[:, :, 0], axis=1) == 1), "NATIVE_LABEL")
    expected = np.column_stack(
        [
            groups[:, 0, 2],
            groups[:, :, 3].max(1),
            groups[:, :, 4].min(1),
            groups[:, -1, 5],
            groups[:, :, 6].sum(1),
            groups[:, -1, 7],
        ]
    )
    return dict(
        count=len(native),
        prices=int((expected[:, :4] != native[:, 2:6]).any(1).sum()),
        volume=int((expected[:, 4] != native[:, 6]).sum()),
        oi=int((expected[:, 5] != native[:, 7]).sum()),
    )


def compare_daily(d, minutes, days):
    """A complete trading date can include the evening before a weekend."""
    actual = days[days[:, 0] == minute_id(d)]
    traded = minutes[minutes[:, 6] > 0]
    if len(actual) != 1 or not len(traded):
        return dict(day_count=0, day_missing_mismatch=1)
    ohlc = [traded[0, 2], max(traded[:, 3]), min(traded[:, 4]), traded[-1, 5]]
    return dict(
        day_count=1,
        day_prices=int(list(actual[0, 2:6]) != ohlc),
        day_volume=int(sum(traded[:, 6]) != actual[0, 6]),
        day_oi=int(minutes[-1, 7] != actual[0, 7]),
    )


def prior_changes(d, days):
    """Reconstruct the signed higher-timeframe evidence with ISO weeks and scalar ranges."""
    history = []
    by_week = {}
    for row in days:
        day = date(1970, 1, 1) + timedelta(days=int(row[0]) // 1440)
        if day >= d:
            continue
        history.append(row)
        week = day.isocalendar()[:2]
        if week != d.isocalendar()[:2]:
            by_week.setdefault(week, []).append(row)
    require(len(history) >= 21 and by_week, "SHORT_PRIOR")
    week = by_week[max(by_week)]
    atr = float(atr14(days, d))
    require(atr > 0, "SAMPLE_RANGE")
    result = {
        f"d{k}": round((int(history[-1][5]) - int(history[-1 - k][5])) / atr, 4)
        for k in (1, 3, 5, 10, 20, 60)
        if len(history) > k
    }
    result["week"] = round((int(week[-1][5]) - int(week[0][2])) / atr, 4)
    return result


def atr14(ds, asof):
    closed = ds[ds[:, 0] < minute_id(asof)]
    recent = closed[-15:]
    require(len(recent) == 15, "NO_ATR")
    values = []
    for prev, v in zip(recent, recent[1:]):
        high, low, close = [int(a) for a in (v[3], v[4], prev[5])]
        values.append(max(high - low, abs(high - close), abs(low - close)))
    # Preserve exact integer tick boundaries through the stop multiplier.
    return Fraction(sum(values), 14)


def reference_leg(p, d, prev, mins, origin, end, side, lag, mode, atr):
    """Scalar replay with Decimal fees, no calls into the projection engine."""
    cross = mode in ("ON", "SW")
    begin = origin + lag
    final = end + lag * int(cross)
    cfg = COSTS[p.upper()]
    spec = cfg["parameters"]
    mult = int(spec["multiplier"])
    cap = int(Decimal(cfg["cap"]) * 100)

    def charge(px, action):
        rule = spec["fees"][action]
        rate = Decimal(rule["value"])
        amt = rate * 100 if rule["basis"] == "CNY_PER_LOT" else Decimal(int(px)) * mult * rate
        return int(amt.to_integral_value(rounding=ROUND_CEILING))

    prices = {int(r[0]): tuple(map(int, r[2:7])) for r in mins if begin <= int(r[0]) <= final + 2}
    if begin not in prices or not prices[begin][-1]:
        return "unfilled"
    entry = prices[begin][0]
    step = tick(p, prev if cross else d)
    multiple = {"ON": ".9", "SW": "1.4"}.get(mode, ".6")
    ticks = ceil(Fraction(atr) * Fraction(multiple) / step)
    if cross:
        ticks = max(ticks, 3)
    else:
        bound = entry + cap // mult + 2 * step
        while ticks >= 3 and (ticks + 4) * step * mult + charge(bound, "open") + charge(bound, "close_today") > cap:
            ticks -= 1
        if ticks < 3:
            return "budget"
    raw = entry - side * step * ticks
    worst = 0

    def leg(px, kind, sgn, inc):
        return [charge(px + sgn * inc * k, kind) + mult * k * inc for k in (1, 2)]

    for when, (op, hi, low, cl, vol) in sorted(prices.items()):
        if not vol:
            continue
        early = not cross or when < minute_id(prev, 20, 50)
        step2 = step if early else tick(p, d)
        stop = (raw // step2 if side > 0 else ceil(Decimal(raw) / step2)) * step2
        reached = (low <= stop if side == 1 else hi >= stop) and when < final
        if reached:
            px = min(op, stop) if side > 0 else max(op, stop)
            worst = min(worst, (px - entry) * side * mult)
        elif when >= final:
            px = op
            worst = min(worst, (op - entry) * side * mult)
        else:
            worst = min(worst, ((low if side == 1 else hi) - entry) * side * mult)
            continue
        fi, fi2 = leg(entry, "open", side, step)
        fo, fo2 = leg(px, "close_today" if early else "close_yesterday", -side, step2)
        old, old2 = leg(px, "close_yesterday", -side, step2)
        budget = step * ticks * mult + fi2 + leg(raw, "close_yesterday" if cross else "close_today", -side, step)[1]
        return Leg(
            (px - entry) * side * mult,
            fi,
            fo,
            fi2,
            fo2,
            old,
            old2,
            step * mult,
            step2 * mult,
            int(reached),
            int(reached and px != stop),
            int(early),
            max(0, when - final),
            worst,
            budget,
            int(min(prices[begin][-1], vol) < 5),
        )
    return "unresolved"


def independent(p, d, prev, mins, ds, row, cross):
    counts = Counter()
    arms = ("ON", "SW") if cross else tuple(row["moves"])
    for h in arms:
        if cross:
            origin = minute_id(prev, 14, 45)
            end = minute_id(d, 9, 15) if h == "ON" else minute_id(d, 14, 45)
        else:
            key, to = WITHIN[h]
            origin = minute_id(prev, 21, 15) if key == "night" else minute_id(d) + OFFSETS[key]
            end = minute_id(prev if h == "N" else d) + to
        atr = atr14(ds, prev if cross else d)
        for i, (lag, side) in enumerate((t, s) for t in DELAYS for s in SIDES):
            expected = (row[h] if cross else row["moves"][h])[i]
            scalar = reference_leg(p, d, prev, mins, origin, end, side, lag, h, atr)
            counts["intervals"] += 1
            if canonical(expected) != canonical(scalar):
                counts["interval_mismatch"] += 1
                if isinstance(expected, str) or isinstance(scalar, str):
                    counts["availability_mismatch"] += 1
                else:
                    for field, u, v in zip(Leg._fields, expected, scalar, strict=True):
                        counts["diff_" + field] += int(u != v)
    return counts


def spot(stage, stamp):
    timer = Pacer()
    authorize(stage)
    require(report_path(stage).exists(), "UNFINISHED_STAGE")
    rows = calendar()
    idx = next(i for i, r in enumerate(rows) if r[0].isoformat() == stamp)
    d, prev, front = rows[idx]
    prior = rows[idx - 1][2]
    selected = SAMPLE[stage][stamp]
    anchor = rows[idx + 1][0]
    past = [r[0] for r in rows[idx - 80 : idx]]
    n = next(j for j, (lo, hi) in enumerate(chunks(rows, stage)) if lo <= idx < hi)
    original = read_panel(stage, n)
    totals = {}
    with connection(anchor) as api:
        keys = {m[p]: p for m in (front, prior) for p in selected if m[p]}
        specs(api, keys)
        timer.pace()
        for p in selected:
            s = front[p]
            old = prior[p]
            daily, minutes = read(api, s, p, d, prev, d, 145, 1250)
            generated = active_day(d, prev, p, s, minutes, daily, past)
            expect = original[p][stamp].copy()
            link = expect.pop("from_prior")
            stat = Counter(repeated_days=1, main_mismatch=int(canonical(generated) != canonical(expect)))
            field = span(minutes, minute_id(prev, 21), minute_id(d, 15))
            stat["minutes"] = len(field)
            stat.update(compare_daily(d, field, daily))
            closed = prior_changes(d, daily)
            stat["prior_checks"] = len(closed) - 1
            stat["weekly_checks"] = 1
            for key, value in closed.items():
                stat["weekly_mismatch" if key == "week" else "prior_mismatch"] += int(
                    value != expect.get("higher", {}).get(key)
                )
            for duration in (5, 15):
                raw = api.get_kline_serial(s, duration * 60, data_length=200)
                native = bars(raw, minute_id(prev, 21), minute_id(d, 15), duration * 60)
                for key, value in compare_bars(field, native, duration).items():
                    stat[f"m{duration}_" + key] = value
            stat.update(independent(p, d, prev, minutes, daily, generated, False))
            if old:
                if old != s:
                    daily, minutes = read(api, old, p, d, prev, d, 145, 1250)
                    stat["rolls"] = 1
                prior_mark = prior_position(d, prev, p, old, minutes, daily, past)
                stat["link_mismatch"] = int(canonical(prior_mark) != canonical(link))
                if prior_mark:
                    stat.update(independent(p, d, prev, minutes, daily, prior_mark, True))
            totals[p] = dict(stat)
            timer.pace()
    save(OUT / "audit" / f"{stamp}.json", dict(stage=stage, day=stamp, checks=totals))
    timer.pace()
    log(
        stage,
        stamp,
        "checked",
        len(totals),
        "products",
        sum(a["intervals"] for a in totals.values()),
        "intervals",
        sum(
            v
            for r in totals.values()
            for k, v in r.items()
            if "mismatch" in k or k.endswith(("prices", "volume", "oi"))
        ),
        "differences",
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=tuple(SPLITS))
    parser.add_argument("date")
    args = parser.parse_args()
    require(
        args.date in SAMPLE[args.stage] and date.fromisoformat(args.date).isoformat() == args.date, "UNPLANNED_SAMPLE"
    )
    spot(args.stage, args.date)


if __name__ == "__main__":
    scoped(main)
