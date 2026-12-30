import numpy as np
import pytest
from focus_miss import DAYS, Panel, draw, sample, drop, source, codes
from test_focus_placebo import proposal


def test_suppression_is_paired_across_budgets_and_nested_across_levels():
    n = 500
    a, b, c = (draw(89, k, n) for k in ("miss05", "miss10", "miss20"))
    assert np.all((a < 0) <= (b < 0)) and np.all((b < 0) <= (c < 0))
    t = draw(89, "clock", n)
    assert set(t) == set(range(16))
    assert np.array_equal(draw(89, "clock10", n), np.where(b < 0, -1, t))
    assert not np.array_equal(t, draw(90, "clock", n))
    with pytest.raises(ValueError, match="EXPERIMENT"):
        draw(89, "new", n)


def test_suppressed_and_out_of_band_signals_use_no_cash_or_occupancy():
    net, age = codes(["band", proposal(0, 1, 50000, [-100000, 400])["paths"]["base"], "empty"], "base")
    assert net.tolist() == [0, -100800, 0, 0]
    assert age.tolist() == [0, 2, 0, 0]


def test_missing_a_fill_releases_later_trades_and_forces_new_budget_decisions():
    x = Panel(
        DAYS[:4],
        {
            "F3": (
                proposal(0, 1, 95000, [50000, 40000]),
                proposal(1, -1, 140000, [-40000]),
                proposal(2, -1, 150000, [70000]),
                False,
            )
        },
    )
    a = drop(x, "F3", 1500, "base", set())
    b = drop(x, "F3", 1500, "base", {DAYS[0]})
    assert [q.begin for q in a.orders] == [0, 2]
    assert [q.begin for q in b.orders] == [1]
    assert b.stages["budget"] == 1 and b.cash == source.START - 41200
    # Independently compare every sampled column against a complete veto replay.
    values, _, fills, _ = sample(x, "F3", 1500, "base", 0, None, "miss20", n=60)
    masks = [draw(i, "miss20", 60) for i in range(3)]
    for j in range(60):
        q = drop(x, "F3", 1500, "base", {DAYS[i] for i, m in enumerate(masks) if m[j] < 0})
        assert (values[j], fills[j]) == (q.cash - source.START, len(q.orders))
