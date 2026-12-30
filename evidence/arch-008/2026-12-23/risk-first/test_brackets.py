from datetime import date, timedelta
from dataclasses import replace
import numpy as np
import pytest

from harvest import code_valid
from intraday import fees, protect, path
from riskbase import src, old, POOLS, NAMES
from triggers import Back, Features, signal, history, slot, features, relative_strength


def bars(start, n):
    return np.array([[start + k, k, 100000, 100100, 99900, 100000, 12, 1] for k in range(n)], dtype=np.int64)


def test_calendar_delivery_time():
    d = date(2026, 12, 21)
    prev = date(2026, 12, 18)
    assert slot(d, prev, "night") == src.minute_id(prev, 22)
    assert slot(d, prev, "gap") == src.minute_id(d, 9, 15)
    assert not code_valid("DCE.pp", "DCE.pp2612", d)
    assert code_valid("CZCE.CF", "CZCE.CF701", d)
    assert not code_valid("DCE.pp", "DCE.pp2501", d)
    assert not code_valid("DCE.pp", "KQ.m@DCE.pp", d)
    assert set(POOLS) == set(NAMES) == set(src.PRODUCTS)


def test_prior_day_and_previous_closed_week_only():
    d = date(2026, 12, 16)
    past = [d - timedelta(days=k) for k in range(32, 0, -1) if (d - timedelta(days=k)).weekday() < 5]
    data = bars(0, len(past) + 1)
    data[:, 0] = [src.minute_id(x) for x in past + [d]]
    data[-4, 5] += 100
    a = history(d, data, past)
    assert a[0].week > 0
    data[-1, 2:6] += 1234500
    assert history(d, data, past) == a
    data[-3, 2:6] += 10000
    assert history(d, data, past)[0].week > 0
    data[-2, 0] += 1440
    assert history(d, data, past) is None


def test_bars_60_do_not_span_lunch():
    d, prev = date(2026, 12, 16), date(2026, 12, 15)
    hour = bars(src.minute_id(d, 10, 30), 60)
    hour[-1, 5] += 100
    pm = bars(src.minute_id(d, 13, 30), 15)
    pm[-1, 5] -= 100
    a = np.vstack([hour, pm])

    def call(arr):
        return features(d, prev, "resume", arr, (None, 100000, 14000), None)

    x = call(a)[0]
    assert x.hour == 1000 and x.move5 == x.move15 == x.move1 == -1000
    assert call(a[1:]) is None
    with pytest.raises(ValueError, match="FUTURE_MINUTE"):
        call(np.vstack([a, bars(src.minute_id(d, 13, 45), 1)]))


def test_overnight_anchor_and_missing_bars():
    d, prev = date(2026, 12, 21), date(2026, 12, 18)
    prev_hour = bars(src.minute_id(prev, 14), 60)
    today = bars(src.minute_id(d, 9), 15)
    night = bars(src.minute_id(prev, 21), 60)
    night[-1, 5] += 100

    def call(hours):
        return features(d, prev, "gap", np.vstack([prev_hour, hours, today]), (None, 100000, 14000), None)

    assert call(night)[0].hour > 0
    assert call(night[:0])[0].hour == 0
    assert call(night[1:]) is None


def test_gap_raw_regime_and_threshold():
    back = Back(0, 0, 0, 9500, 0, 0)
    f = Features(-100, -300, -1400, 0, 0, 0, 2100, 700, 0, None)
    assert signal("gap", back, f) == (-1, True)
    assert signal("gap", back, f, 120) == (0, False)
    assert signal("gap", replace(back, trend=1), f) == (-1, False)
    assert all(v is None for v in relative_strength({i: (back,) for i in range(5)}).values())


@pytest.mark.parametrize("side", [1, -1])
def test_order_stop_collision_and_gap(side):
    p = "DCE.pp"
    q = bars(-15, 15)
    plan = protect(p, side, 100, q, "drive", 100000)
    assert plan.gate.risk == 4900 and plan.gate.margin == 100300
    assert plan.gate.reward == 1100 and plan.gate.band_ticks == 1
    b = bars(0, 30)

    def run():
        return path(p, 100, plan, b, 0, 20, 3)

    assert run().kind == "time"
    b[4, 3], b[4, 4] = 101000, 99000
    hit = run()
    assert hit.kind == "stop" and hit.both == 1 and hit.gross == -2000 and hit.end == 4
    b[4, 2] = 100000 + side * 1000
    assert run().kind == "target" and run().gross == 4000
    b[4, 2] = 100000 - side * 900
    assert run().jump == 1 and run().gross == -4500
    b[1, 3], b[1, 4] = 101000, 99000
    assert run() == "expired"


def test_disconnected_paths():
    plan = protect("DCE.pp", 1, 100, bars(-15, 15), "drive", 100000)
    a = bars(0, 25)

    def replay():
        return path("DCE.pp", 100, plan, a, 0, 20, 3)

    a[20:, 6] = 0
    assert replay() == "no_exit"
    a[22, 6] = 1
    assert replay().end == 22 and replay().thin
    a[3, 6] = 0
    assert replay() == "no_print"
    a[3, 6] = 10
    a[3, 2] += 200
    assert replay() == "band"


def test_cost_rules():
    assert fees("CZCE.CF", 1, 1200000, 1205000, 500, 1) == (860, 430)
    assert fees("DCE.i", 1, 100000, 100000, 50, 1) == (2001, 2001)
    assert old.tick("DCE.y", date(2026, 4, 10)) == 100
    assert old.tick("SHFE.au", date(2021, 2, 2)) == 2
