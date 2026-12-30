"""Pure strategy checks. Only synthetic final candles are used here."""

from datetime import date, datetime, timedelta, UTC
from decimal import Decimal as D

import pytest

from futures_agent_os.agent_orchestration.bar_candidate import (
    BREAKOUT,
    PULLBACK,
    Candle,
    Economics,
    background,
    propose,
)

PARAMS = dict(
    tick_size="1",
    multiplier="10",
    fees={
        "open": dict(basis="CNY_PER_LOT", value="1"),
        "close_today": dict(basis="CNY_PER_LOT", value="2"),
    },
)
START = datetime(2026, 12, 1, 1, tzinfo=UTC)
DAYS = [date(2026, 11, d) for d in (20, 23, 24, 25, 26, 27, 30)]
ECON = Economics.from_parameters(PARAMS)


def candle(o=100, h=101, low=99, c=100, v=3):
    return Candle(*map(D, (o, h, low, c, v)))


def reflect(c):
    return Candle(220 - c.open, 220 - c.low, 220 - c.high, 220 - c.close, c.volume)


def history(arm=PULLBACK, short=False):
    minutes = [candle()] * 25 + [candle(100, 101, 98, 100)] * 4 + [candle(100, 102, 100, 101)]
    if arm == BREAKOUT:
        minutes[-5:] = [candle(100, 102, 100, 101)] * 4 + [candle(101, 104, 101, 104)]
    days = [(d, candle(100, 103, 99, 102)) for d in DAYS]
    if short:
        return [reflect(c) for c in minutes], [(d, reflect(c)) for d, c in days]
    return minutes, days


def candidate(minutes, days, arm=PULLBACK, cap="500", elapsed=30, end=75, costs=ECON):
    context = background(date(2026, 12, 1), days, costs.tick)
    return propose(
        arm,
        minutes,
        context,
        costs,
        D(cap),
        START + timedelta(minutes=elapsed, seconds=3),
        START,
        START + timedelta(minutes=end),
        "f" * 64,
    )


@pytest.mark.parametrize("short", [False, True])
@pytest.mark.parametrize("arm,ref,stop,target", [(PULLBACK, 101, 97, 109), (BREAKOUT, 104, 99, 114)])
def test_geometry_reflects_prices_and_costs(short, arm, ref, stop, target):
    bars, days = history(arm, short)
    s = candidate(bars, days, arm)["candidate"]
    assert s["direction"] == ("SHORT" if short else "LONG")
    assert [D(s[k]) for k in ("trigger", "stop", "target")] == [220 - n if short else n for n in (ref, stop, target)]
    assert s["frames"]["completed_week"] == ["2026-11-23", "2026-11-27"]
    assert s["frames"]["previous_trading_day"] == "2026-11-30"
    assert s["expires_at"] == (START + timedelta(minutes=35)).isoformat()
    assert s["exit_deadline"] == (START + timedelta(minutes=45)).isoformat()
    assert D(s["estimated_stressed_stop_loss_cny"]) == D((ref - stop + 3) * 10 + 3)
    assert D(s["estimated_stressed_target_net_cny"]) == D((target - ref - 3) * 10 - 3)
    assert not candidate(bars, days, arm, cap="62.99")["candidate"]


def test_week_requires_prior_day_witness_and_never_consumes_current_date():
    _, days = history()
    with pytest.raises(ValueError, match="INCOMPLETE_WEEK"):
        background(date(2026, 12, 1), days[1:], D(1))
    for sample in (days + [(date(2026, 12, 1), candle())], days + days[-1:], days[::-1]):
        with pytest.raises(ValueError, match="INVALID_DAILY_SEQUENCE"):
            background(date(2026, 12, 1), sample, D(1))
    c = background(date(2026, 11, 30), days[:-1], D(1))
    assert c.previous_date == date(2026, 11, 27) and c.trading_days == 5
    # The last complete exchange week can have fewer than five days.
    assert background(date(2026, 11, 30), days[:-2], D(1)).trading_days == 4


def test_quarter_hour_is_aligned_to_session_never_rolling_or_in_progress():
    bars, days = history()
    bars[5:20] = [candle(102, 104, 96, 98)] * 15
    bars[20:25] = [candle(100, 108, 99, 100)] * 5
    signal = candidate(bars, days, elapsed=40)["candidate"]
    assert signal["frames"]["fifteen_minute_vote"] == -1 and D(signal["range_ticks"]) == 8
    assert signal["continuation_allowance_ticks"] == 1
    # No current-quarter influence on the 15m direction. The day and week votes now split.
    days[-1] = (days[-1][0], reflect(days[-1][1]))
    assert not candidate(bars, days, elapsed=40)["candidate"]


def test_partial_or_illiquid_series_never_effective():
    bars, days = history()
    assert not candidate(bars[:-1], days)["candidate"]
    assert candidate(bars[:-1] + [candle(v=0)], days)["input_failure"] == "NO_TRADED_VOLUME"
    assert not candidate(bars[:-1] + [candle(c=102)], days)["candidate"]
    assert not candidate(bars, days, elapsed=20)["candidate"]
    assert not candidate(bars, days, elapsed=31)["candidate"]
    assert not candidate(bars, days, end=45)["candidate"]
    assert not candidate(bars[:-1] + [candle()], days)["candidate"]
    with pytest.raises(ValueError):
        Economics.from_parameters({**PARAMS, "tick_size": "0"})
    fees = {
        "open": {"basis": "NOTIONAL_RATE", "value": "0.001"},
        "close_today": {"basis": "NOTIONAL_RATE", "value": "0.002"},
    }
    s = candidate(bars, days, costs=Economics.from_parameters({**PARAMS, "fees": fees}))["candidate"]
    assert D(s["estimated_stressed_stop_loss_cny"]) == D("70") + D("1.03") + D("1.92")
