from datetime import date, timedelta

import numpy as np
import pytest
from intervals import economics, tick, minute_path, prior, checkpoint, Leg, active_day
from sources import PRODUCTS, dated_map, minute_id, exact
from collect import jobs


def candles(stamps, base=100000):
    return np.array([[s, k, base, base + 100, base - 100, base, 10, 30] for k, s in enumerate(stamps)], dtype="int64")


def test_mapping_lag_and_carry():
    a, b, c = [date(2022, 6, 6) + timedelta(days=k) for k in range(3)]

    def names(month):
        return [p + ("2" if p == "CZCE.CF" else "22") + month for p in PRODUCTS]

    r = dated_map([a, b, c], {a: names("05"), b: names("09"), c: names("10")})
    assert r[0][2:] == names("05")
    assert r[1][2:] == names("09")
    rows = [(b, a, dict(zip(PRODUCTS, names("05")))), (c, b, dict(zip(PRODUCTS, names("09"))))]
    keys, now, past = jobs(rows, 1, 2)
    assert len(keys) == 20 and now["DCE.c2209"] == past["DCE.c2205"] == [1]
    assert not exact("DCE.i", "KQ.m@DCE.i") and not exact("DCE.i", "DCE.i2299")
    with pytest.raises(ValueError, match="NO_PRIOR_MAP"):
        dated_map([a, b, c], {a: names("05")})


def test_price_intervals():
    assert tick("SHFE.au", date(2019, 12, 9)) == 5
    assert tick("SHFE.au", date(2019, 12, 10)) == 2
    assert tick("DCE.y", date(2026, 4, 9)) == 200
    assert tick("DCE.y", date(2026, 4, 10)) == 100
    assert economics("DCE.i").leg(100000, 50, 1, True) == (6001, 11001)
    assert economics("DCE.i").leg(100000, 50, 1, False) == (6000, 10999)
    assert economics("SHFE.au").leg(60000, 2, -1, False) == (2000, 4000)
    assert economics("SHFE.au").leg(60000, 2, -1, False, True) == (4000, 6000)


def path(b, side=1):
    return minute_path(b, 10, 15, side, economics("DCE.c"), 100, 100, 1000, "AD", 100)


def test_causal_price_time_and_guards():
    b = candles(range(9, 19))
    b[0, 4] = 100
    b[6, 4] = 100
    b[6, 2] = 100500
    assert path(b).gross == 5000 and path(b).stopped == 0
    assert path(b, -1).gross == -5000
    b[1, 6] = 0
    assert path(b) == "unfilled"
    b[1, 6] = 1
    b[6:, 6] = 0
    assert path(b) == "unresolved"
    assert path(b[:2]) == "unresolved"


def test_open_gap_stop_and_watermark():
    b = candles(range(10, 19))
    b[0, 4] = 99000
    p = path(b)
    assert p.gross == -6000 and p.stopped == 1 and p.gap == 0
    b[0, 4] = 99900
    b[1, 2] = 98500
    b[1, 4] = 98500
    assert path(b).gross == -15000 and path(b).gap == 1 and path(b).worst == -15000
    b[1, 6] = 0
    assert path(b).gross == 0
    b[1, 6] = 1
    b[1, 2] = 101000
    b[1, 3] = 101000
    assert path(b, -1).gross == -10000 and path(b, -1).gap


def test_time_exit_after_zero_volume():
    b = candles(range(10, 19))
    b[5:7, 6] = 0
    b[7, 2] = 100300
    assert path(b).gross == 3000 and path(b).exit_lag == 2
    b[7, 6] = 0
    assert path(b) == "unresolved"


def test_cross_date_fee_and_tick_side():
    b = candles(range(10, 18), 40000)
    b[:, 3] = 40001
    b[:, 4] = 39999
    p = minute_path(b, 10, 15, 1, economics("SHFE.au"), 5, 2, 100, "SW", 12)
    assert isinstance(p, Leg) and p.early == 0
    assert p.charge_in == 7000 and p.charge_out == 4000 and p.slip_in == 5000 and p.slip_out == 2000
    b[0, 4] = 39000
    p = minute_path(b, 10, 15, 1, economics("SHFE.au"), 5, 2, 100, "SW", 12)
    assert p.early == 1 and p.charge_out == 5000 and p.old_out == 7000
    # A carried stop at 39985 must hit the less favorable 39984 on the 2-fen grid.
    b[0, 4] = 39999
    b[2, 4] = 39984
    p = minute_path(b, 10, 15, 1, economics("SHFE.au"), 5, 2, 10, "SW", 12)
    assert p.stopped == 1 and p.gross == -16000


def test_budget_conservative_under_cost_stress():
    for product in PRODUCTS:
        b = candles(range(10, 19))
        cost = economics(product)
        s = tick(product, date(2025, 7, 8))
        for side in (1, -1):
            p = minute_path(b, 10, 15, side, cost, s, s, 20000, "AD", 100)
            assert p == "budget" or 0 < p.budget <= cost.cap


def background():
    t = date(2024, 4, 3)
    d = [t - timedelta(days=k) for k in range(100, -1, -1) if (t - timedelta(days=k)).weekday() < 5]
    q = candles([minute_id(x) for x in d])
    return t, d, q


def test_daily_weekly_and_intraday_future_invariance():
    t, d, q = background()
    q[-4, 5] += 100
    q[-2, 5] -= 100
    a = prior(t, q, d[:-1])
    assert a[4]["week"] > 0 and a[4]["d1"] < 0
    q[-1, 2:] = 99999999
    assert a == prior(t, q, d[:-1])
    b = candles(range(0, 30))
    b[1, 2] += 100
    b[10, 2] += 100
    b[14, 5] -= 100
    v = checkpoint(b, 0, 15, a)
    assert v["m5"] < v["m15"] < 0 and v["m1"] < 0
    b[15:, 2:] = 999999999
    assert v == checkpoint(b, 0, 15, a)
    assert checkpoint(np.delete(b, 7, 0), 0, 15, a) is None
    assert prior(t, np.delete(q, -3, 0), d[:-1]) is None
    with pytest.raises(ValueError, match="NON_CAUSAL"):
        prior(t, q, d)


def test_signal_cannot_use_the_exit_and_no_synthetic_night():
    t, d, q = background()
    q[:, 3] += 600
    q[:, 4] -= 600
    x = minute_id(t)
    v = candles([x + i for i in list(range(540, 615)) + list(range(630, 690)) + list(range(810, 900))])
    a = active_day(t, d[-2], "DCE.c", "DCE.c2405", v, q, d[:-1])
    assert "night" not in a["x"] and a["day"] == [75, 60, 90]
    v[-5, 2:6] += 200
    b = active_day(t, d[-2], "DCE.c", "DCE.c2405", v, q, d[:-1])
    assert a["x"] == b["x"] and a["moves"]["AD"] != b["moves"]["AD"]
