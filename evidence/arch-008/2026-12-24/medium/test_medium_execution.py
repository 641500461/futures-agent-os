"""Protect the boundary between prior data, opening decisions and path accounting."""

import pytest
from medium_source import WEEK, span, variants, variant, CASES, DAYS, INDEX, grid, month
from medium_execution import terms, replay
from swing_paths import run_path

P = "DCE.pp"
DAY = INDEX["2022-02-07"]


def bar(t, o, h, low, c, n=5):
    return [t, 0, o * 100, h * 100, low * 100, c * 100, n, 10]


def test_exchange_week_and_ages():
    assert WEEK[DAY] and not WEEK[DAY + 1]
    assert {variant(case, fast) for case in CASES for fast in (False, True)} == set(variants(DAY))
    assert set(variants(DAY + 1)) == {"main", "fast"}
    assert [span(k) for k in ("early", "main", "far", "fast", "early_fast", "far_fast")] == [24, 32, 40, 8, 6, 10]


def test_five_bar_gap_occurs_after_entry_and_later_clock_skips_first_quarter():
    s = month(P, DAY)
    bars = {
        (DAY, s): [
            bar(540, 8000, 8001, 7999, 8000),
            bar(545, 7990, 7990, 7985, 7985),
            bar(550, 7990, 7999, 7990, 7990),
            bar(555, 7999, 8000, 7990, 7998),
        ]
    }
    plan = terms(P, DAYS[DAY], 140000, 800000, 300)
    assert plan.distance == 4 * grid(P, DAYS[DAY])
    a = replay(P, s, DAY, DAY + 1, 1, plan, 800000, "main", bars)
    b = replay(P, s, DAY, DAY + 1, 1, plan, 800000, "late", bars)
    assert a.marks == [-5000] and a.gap and a.end_minute == 545
    assert b.marks == [-2000] and not b.gap and b.start_minute == 555
    assert a == run_path(P, s, DAYS, DAY, DAY + 1, 1, plan, 800000, 32, 0, {(DAY, P, s): bars[DAY, s]})


def test_no_trade_or_open_outside_band():
    s = month(P, DAY)
    plan = terms(P, DAYS[DAY], 140000, 800000, 300)
    for n, expected in ((0, "empty"), (7, "band")):
        assert (
            replay(P, s, DAY, DAY + 1, -1, plan, 800000, "main", {(DAY, s): [bar(540, 8100, 8101, 8090, 8095, n)] * 3})
            == expected
        )
    with pytest.raises(ValueError):
        terms(P, DAYS[DAY], 0, 800000, 300)
