from datetime import date
from decimal import Decimal
import random

import numpy as np
import pytest

from intervals import minute_path, economics, tick
from sources import minute_id, PRODUCTS
from spotcheck import compare_bars, reference_leg, atr14


def test_nine_tick_stop_does_not_round_up_due_to_repeating_atr():
    # 90 ticks of total range / 14 * 1.4 is exactly 9 ticks. Rounding the ATR
    # before multiplying can push this to 9.000...001 and hide a real stop.
    prev, d = date(2025, 6, 16), date(2025, 6, 17)
    history = np.array(
        [
            [minute_id(prev) - i * 1440, i, 250000, 250000 + (1200 if i == 1 else 600), 250000, 250000, 10, 2]
            for i in range(15, 0, -1)
        ]
    )
    start, end = minute_id(prev, 14, 45), minute_id(d, 14, 45)
    prices = np.array(
        [
            [start + 3, 1, 250000, 250000, 249100, 249100, 12, 9],
            [end + 3, 2, 250000, 250000, 250000, 250000, 15, 9],
        ]
    )
    leg = reference_leg("DCE.c", d, prev, prices, start, end, 1, 3, "SW", atr14(history, prev))
    assert leg.stopped and leg.gross == -9000 and leg.early
    actual = minute_path(
        prices, start + 3, end + 3, 1, economics("DCE.c"), 100, 100, 9000 / 14, "SW", minute_id(prev, 20, 50)
    )
    assert actual == leg


def test_native_aggregate_price_volume_oi_and_clock():
    a = np.array([[i + 10, i, 100 + i, 108 + i, 93 + i, 102 + i, 10 + i, 300 + i] for i in range(10)])
    b = np.array([[10, 1, 100, 112, 93, 106, 60, 304], [15, 2, 105, 117, 98, 111, 85, 309]])
    assert compare_bars(a, b, 5) == dict(count=2, prices=0, volume=0, oi=0)
    for col, attr in ((3, "prices"), (6, "volume"), (7, "oi")):
        corrupt = b.copy()
        corrupt[0, col] += 1
        assert compare_bars(a, corrupt, 5)[attr] == 1
    with pytest.raises(ValueError, match="LABEL"):
        compare_bars(a + 1, b, 5)
    with pytest.raises(ValueError, match="COUNT"):
        compare_bars(a[:-1], b, 5)


@pytest.mark.parametrize("p", PRODUCTS)
def test_scalar_against_numpy_paths(p):
    rng = random.Random(999)
    d, prior = date(2026, 4, 10), date(2026, 4, 9)
    if p == "SHFE.au":
        d, prior = date(2019, 12, 10), date(2019, 12, 9)
    for mode in ("A", "ON", "SW"):
        cross = mode != "A"
        x = tick(p, prior if cross else d)
        y = tick(p, d)
        for k in range(48):
            side = 1 if k % 2 else -1
            lag = 3 if k % 4 < 2 else 5
            rollover = minute_id(prior, 20, 50) if cross else minute_id(d, 16)
            start = minute_id(prior, 14, 45) if cross else minute_id(d, 9, 15)
            end = minute_id(d, 9, 15) if cross else start + 25
            rows = []
            times = (
                (
                    [start + i for i in range(15)]
                    + [minute_id(prior, 21) + i for i in range(15)]
                    + list(range(end - 4, end + 8))
                )
                if cross
                else list(range(start, end + 3))
            )
            v = 100000
            for t in times:
                inc = x if t < rollover else y
                v = (v // inc + rng.randrange(-6, 7)) * inc
                if v <= 10 * inc:
                    v = 40 * inc
                rows.append(
                    [t, t, v, v + inc * rng.randrange(5), v - inc * rng.randrange(5), v, rng.randrange(0, 11), 1]
                )
            bars = np.array(rows)
            atr = rng.randrange(4, 40) * x
            expected = reference_leg(p, d, prior, bars, start, end, side, lag, mode, Decimal(atr))
            actual = minute_path(
                bars, start + lag, end + lag * int(cross), side, economics(p), x, y, atr, mode, rollover
            )
            assert actual == expected
