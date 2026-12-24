"""Check the two possible orders for applying an annual change and a trading filter."""

import pytest

from spread_switches import effects, closed_policy


def test_two_orders_show_interaction_instead_of_claiming_an_additive_gain():
    assert effects(1, 3, 5, 10) == (9, 2, 7, 4, 5, 3)
    assert effects(1, 3, 1, 3) == (2, 2, 0, 0, 2, 0)
    assert effects(2, 2, 1, 1) == (-1, 0, -1, -1, 0, 0)
    assert effects(-5, 0, -5, 0) == (5, 5, 0, 0, 5, 0)
    assert effects(0, 0, 0, 0) == (0, 0, 0, 0, 0, 0)


def test_only_closed_training_windows_and_explicit_cash():
    decisions = {
        str(y): dict(training_end=f"{y - 1}-12-30", pick="T4-1500" if y % 2 else None) for y in range(2023, 2027)
    }
    assert closed_policy(decisions) == {2023: ("T4", 1500), 2024: None, 2025: ("T4", 1500), 2026: None}
    decisions["2023"]["training_end"] = "2023-01-02"
    with pytest.raises(ValueError, match="TRAIN_BEFORE"):
        closed_policy(decisions)
