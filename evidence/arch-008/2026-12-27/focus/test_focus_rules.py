from types import SimpleNamespace
import pytest
from focus_rules import CU, HOG, PP, KEYS, PLAN, PRODUCTS, TIERS, compressed, curve_data, vote


@pytest.mark.parametrize("d", [-1, 1])
def test_hog_swing_distinguishes_trend_countermove_and_cycle(d):
    z = dict(am_net=d, q=d, box20=d, d20=d, weekly=d, d5=-d, d60=d, above5=d, box10=d, escape=d, pulse=True)
    assert vote(HOG, z) == (d, ("H0", "H1", "H2", "H3", "H6"))
    assert vote(HOG, dict(z, q=0)) == (0, ())
    assert vote(HOG, dict(z, d20=-d, d5=d, box20=0)) == (d, ("H0", "H4"))
    assert vote(HOG, dict(z, d5=d, box20=0)) == (d, ("H0", "H2", "H5"))


@pytest.mark.parametrize("d", [-1, 1])
def test_pp_level_and_change_can_disagree(d):
    z = dict(am=d, d20=d, weekly=d, slope5=0, slope20=d, pos=4 if d == 1 else 0, neg=4 if d == -1 else 0, level=d)
    assert vote(PP, z) == (d, ("F0", "F1", "F2", "F3", "F4", "F6"))
    assert vote(PP, dict(z, level=-d, slope5=d)) == (d, ("F0", "F1", "F5"))
    assert vote(PP, dict(z, weekly=-d, slope5=-d)) == (d, ("F0", "F4"))
    assert vote(PP, dict(z, am=-d)) == (0, ())
    assert vote(PP, dict(z, level=0)) == (d, ("F0", "F1"))


def test_spread_uses_the_same_maturity_for_both_comparisons():
    near = SimpleNamespace(ref=52, closes=[160] * 40 + [48] * 16 + [52] * 4 + [50])
    far = SimpleNamespace(ref=53, closes=[50] * 21)
    assert curve_data(near, far) == dict(level=-1, slope5=1, slope20=1, pos=4, neg=0)
    with pytest.raises(ValueError, match="CURVE_HISTORY"):
        curve_data(near, None)


@pytest.mark.parametrize("d", [-1, 1])
def test_copper_close_confirm_and_open_interest_absolute_change(d):
    z = dict(am=d, escape=d, q=0, build=1, nr=True, narrow=False, rank=12)
    assert vote(CU, z) == (d, ("C0", "C1", "C2", "C3", "C5", "C6"))
    assert vote(CU, dict(z, nr=False, rank=13)) == (d, ("C0", "C2"))
    assert vote(CU, dict(z, build=0, rank=13)) == (d, ("C0", "C1"))
    assert vote(CU, dict(z, q=-d)) == (0, ())
    assert vote(CU, dict(z, escape=-d)) == (0, ())


def test_copper_tr_excludes_first_close_and_includes_gaps():
    row = [0, 0, 100, 105, 95, 100]
    rows = [row] * 18 + [[0, 0, 100, 104, 96, 100]] * 3
    assert compressed(rows)
    rows[-1] = [0, 0, 110, 114, 106, 110]
    assert not compressed(rows)
    with pytest.raises(ValueError):
        compressed(rows[1:])


def test_frozen_denominator_includes_controls_and_repeated_paths():
    assert len(PRODUCTS) == 3
    assert sum(len(v) for v in KEYS.values()) * len(TIERS) + len(PRODUCTS) == PLAN["inference"]["family"] == 129
