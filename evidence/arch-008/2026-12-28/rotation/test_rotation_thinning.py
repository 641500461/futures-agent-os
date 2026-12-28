"""Permutations keep the sign, parent time, number of candidates and fixed weak regime."""

from collections import defaultdict
from copy import deepcopy

import numpy as np
import pytest
from rotation_rules import HOG, CU, DAYS
from rotation_thinning import eligible, strata, shuffle, reference, replay, scalar, FAMILY, PAIRS, SPEC
from spread_account import Panel
from test_rotation_breadth import sample


def test_grid_and_ties_are_retained():
    assert len(PAIRS) == 17 and FAMILY == 136 and len(SPEC["contrasts"]) == 17
    r = reference(5, np.array([4, 5, 5, 7]), np.array([5, 6, 6, 8]))
    assert r["equal"] == 2 and r["higher"] == 1 and r["tail"] == 0.8


def test_do_not_trade_before_retest_confirmation():
    q = sample(CU, 13000)
    changed = {**q, "cut": 615}
    with pytest.raises(ValueError, match="SAME_SIGNAL_REQUIRED"):
        eligible(Panel(DAYS[:1], {"B0": [q], "B1": [changed]}), CU, "B0", "B1")


def test_boundaries_and_fixed_reversal_dates():
    a, b = sample(HOG, 15000), sample(HOG, -8000)
    x = Panel(
        DAYS[:4], {"T0": [a, a, None, a], "H1": [None, b, b, None], "H0": [a, None, None, None], "T1": [a, b, b, None]}
    )
    events, weak = eligible(x, HOG, "T0+H1", "T1")
    assert weak == {1, 2} and events[1][1] is b
    y, moved = shuffle(x.days, events, weak, "half", 4, 100)
    assert np.all(y[[1, 2], :] == 1) and np.all(y[:, 2:].sum(axis=0) == 3)
    assert moved == 2
    x.tables["H0"][1] = b
    with pytest.raises(ValueError, match="FIXED_REVERSAL"):
        eligible(x, HOG, "T0+H1", "T1")


@pytest.mark.parametrize("binning", ["half", "year"])
def test_reproducible_signed_labels_by_calendar_bin(binning):
    dates = tuple(f"{y}-{m:02d}-0{d}" for y in (2021, 2022) for m in (6, 7) for d in range(1, 9))
    e = [(i, {"side": -1 if i % 2 == 0 else 1}, i % 4 < 2) for i in range(len(dates))]
    a, n = shuffle(dates, e, set(), binning, [5, 13], 200)
    b, _ = shuffle(dates, e, set(), binning, [5, 13], 200)
    assert n == len(dates) and np.array_equal(a, b)
    buckets = defaultdict(list)
    for i, item, active in e:
        buckets[strata(dates[i], item["side"], binning)].append(i)
    assert len(buckets) == (8 if binning == "half" else 4)
    for ix in buckets.values():
        assert np.all(a[ix, 2:].sum(axis=0) == a[ix, 0].sum())


@pytest.mark.parametrize("c", ["base", "stress"])
def test_occupancy_does_not_look_through_exit_date(c):
    q = sample(CU, 3000, count=2)
    r = sample(CU, 10000)
    r["paths"]["base"]["through"] = DAYS[1]
    for item in (q, r):
        item["paths"]["reverse"] = deepcopy(item["paths"]["base"])
    e = [(0, q, False), (1, r, True)]
    s, _ = shuffle(DAYS[:2], e, set(), "year", 7, 8)
    net, n = replay(e, s, 5000, c)
    for j in range(s.shape[1]):
        m = scalar(DAYS[:2], e, s[:, j], 5000, c)
        assert n[j] == m["trades"] == 1 and net[j] == m["net"]
    assert net[0] - net[1] == 7000
