"""Small boundary cases for the locked follow-up, no connection required."""

from types import SimpleNamespace as N
import pytest
import next_rules as s
from next_paths import flatten, prior_gap, market


def test_er_boundary():
    assert not s.efficient([10] * 21)
    assert s.efficient([10, 15, 12] + [12] * 18)
    assert not s.efficient([10, 16, 12] + [12] * 18)
    with pytest.raises(ValueError):
        s.efficient([1] * 20)


def test_same_hour_c05_filter():
    f = dict(week=-1, trend=1, average=-1, oi=0, last=1, am=1, change=1, efficient=False, nightbreak=0, c05=-1)
    assert s.vote(s.CU, "A", f) == {f"CU{i}": -1 for i in (2, 4, 5, 6, 7, 8)}
    f["nightbreak"] = -1
    assert "CU3" in s.vote(s.CU, "A", f)
    f["c05"] = 0
    assert s.vote(s.CU, "A", f) == {}


def test_age_and_review_thresholds():
    assert flatten("shield", 99, 100, 400, 200, 300, 0)
    assert not flatten("shield", 100, 100, 400, 200, 300, 0)
    assert flatten("guard", 100, 100, 400, 299, 300, 0)
    assert not flatten("guard", 100, 100, 400, 300, 300, 0)
    assert not flatten("stall", -100, 100, 400, 20, 300, 0)
    assert flatten("stall", 199, 100, 400, 200, 300, 1)
    assert not flatten("stall", 200, 100, 400, 200, 300, 1)


def test_jump_reading_excludes_today_and_direction():
    days = s.DAYS[:23]
    by = {market.minute(d): [market.minute(d), 0, 100, 100, 100, 100, 1] for d in days}
    by[market.minute(days[1])][2] = 111
    by[market.minute(days[20])][2] = 91
    by[market.minute(days[21])][2] = 20
    x = N(days=days, daily={(s.CU, "a"): by})
    assert prior_gap(x, s.CU, "a", 21, 1, 5) == 10
    assert prior_gap(x, s.CU, "a", 21, -1, 5) == 15
    assert prior_gap(x, s.CU, "a", 22, 1, 5) == 80
    assert prior_gap(x, s.CU, "a", 22, -1, 5) == 0
