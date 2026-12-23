from __future__ import annotations
import pytest
from session_attribution import hurdle, position_marks, decisions, windows


def test_first_hurdle_conserves_zero_net():
    assert [
        hurdle(*a) for a in ((0, 0, 0, 0), (1, -1, 0, 0), (2, 100, 100, 0), (2, 100, 20, 80), (2, 100, 20, 79))
    ] == ["无成交", "毛额未盈利", "手续费后未盈利", "滑点后未盈利", "净盈利"]


def test_opening_day_and_future_marks_include_their_actual_charges():
    path = [-110, 20, 0, -20, 400]
    assert position_marks(path, 0, 3, -110) == (-110, 0)
    assert position_marks(path, 1, 3, 0) == (20, -20)
    assert position_marks(path, 4, 4, 400) == (400, 0)
    with pytest.raises(ValueError, match="PATH_BALANCE"):
        position_marks(path, 1, 4, 300)


def test_decision_count_is_by_clock_and_side_not_exits():
    assert decisions([0, None]) == (0, 0, 0)
    assert decisions([-1, 0]) == (1, 0, 0)
    assert decisions([1, 1]) == (1, 1, 0)
    assert decisions([1, -1]) == (2, 0, 1)


def test_nonoverlapping_split_is_not_sliding_or_a_parameter_search():
    a = {"2021": 2, "2022": 3, "2023": -2, "2024": 5, "2025": 5, "2026": 1}
    assert windows("fixed", a) == (3, 11)
    assert windows("ridge", dict(list(a.items())[2:])) == (3, 6)
