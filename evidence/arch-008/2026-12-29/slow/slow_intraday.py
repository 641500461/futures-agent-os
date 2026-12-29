"""Bound drawdown of observed 5-minute closes and exits. Never infer a tick or an OHLC order."""

from __future__ import annotations

from slow_rules import DAYS, require
from size_output import ticket


def extrema(tickets):
    """Account for charges at entry and after the gross execution mark.

    The observed low/high (and their first times), daily settle and terminal trade
    tell us a minimum drawdown. Any greater drawdown has to be within one day:
    the earlier peak would otherwise already have been observed. The full
    single-day span therefore caps only the unresolved within-day movement.
    """
    peak = level = lower = widest = 0
    peak_at = from_at = to_at = span_day = None
    last_date = -1
    spans = 0

    def observe(t, v):
        nonlocal lower, peak, from_at, to_at, peak_at
        if v >= peak:
            peak, peak_at = v, t
        if peak - v > lower:
            lower, from_at, to_at = peak - v, peak_at, t

    for item in tickets:
        start = item["i"]
        trace = item["trace"]
        require(start > last_date and 0 < len(trace) == len(item["marks"]), "SINGLE_SEAT")
        a, b, c, d = item["cost"]
        require(min(a, b, c, d) >= 0, "COST")
        initial = level - a - c
        observe(item["start"], initial)
        require(sum(item["marks"]) == item["net"] == item["gross"] - a - b - c - d, "FEES")
        for j, (sample, change) in enumerate(zip(trace, item["marks"], strict=True)):
            low_time, low, high_time, high, finish = sample
            terminal = j == len(trace) - 1
            last_date = start + j
            require(
                item["start"] <= min(low_time, high_time) <= max(low_time, high_time) <= finish <= item["end"]
                and low <= high
                and (low_time != high_time or low == high),
                "TIMES",
            )
            spans += 1
            if high - low > widest:
                widest = high - low
                span_day = DAYS[last_date]
            for t, v in sorted(((low_time, low), (high_time, high))):
                observe(t, initial + v)
            level += change
            closing = level - initial + ((b + d) if terminal else 0)
            require(
                low <= closing <= high and (not terminal or (finish == item["end"] and closing == item["gross"])),
                "SETTLEMENT",
            )
            observe(finish, initial + closing)
            observe(finish, level)
    return dict(
        net=level,
        sessions=spans,
        lower=lower,
        upper=max(lower, widest),
        peak_at=from_at,
        trough_at=to_at,
        span=widest,
        span_day=span_day,
    )


def risk_record(book, m):
    s = extrema(ticket(o) for o in book.orders)
    require(m["dd"] <= s["lower"] <= s["upper"] and s["net"] == m["net"], "CLOSING_PATH")
    return dict(day_close=m["dd"], **s)
