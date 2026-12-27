from types import SimpleNamespace
import pytest
from focus_eval import compare, without_best, DAYS, PAIR_FAMILY, resample


def test_best_year_removed_before_nonoverlapping_winners():
    a = [("21", 400), ("21", -20), ("22", 100), ("22", 200), ("23", 250), ("23", 40), ("24", -80)]
    y = {"21": 380, "22": 300, "23": 290, "24": -80}
    assert without_best(y, a) == dict(best_year="21", after_year=510, after_both=-40)
    assert without_best({"21": -1, "22": -2}, [("21", -1), ("22", -2)])["after_year"] == -3


def book(xs):
    orders = [
        SimpleNamespace(begin=i, end=i, months=["cu"], side=1, priced=SimpleNamespace(net=v))
        for i, v in enumerate(xs)
        if v
    ]
    return SimpleNamespace(orders=orders, days=DAYS[: len(xs)], net=list(xs), cash=100 + sum(xs))


def test_avoided_loss_is_not_a_new_profit_and_identical_dates_cannot_change_cash():
    left = book([-120, 0, 350, 0])
    right = book([0, 50, 350, -30])
    row, flows = compare(left, right)
    assert row["kept"] == 1 and row["contribution"] == 20 and row["foregone"] == -120
    assert flows == [120, 50, 0, -30] and row["delta"] == 140 and row["ex3"] == -30
    with pytest.raises(ValueError, match="UNIT_MISMATCH"):
        compare(left, book([-119, 0, 350, 0]))


def test_family_is_not_reduced_for_identical_or_zero_returns():
    assert PAIR_FAMILY == 132
    s = [0] * len(DAYS)
    assert resample({1: s, 2: s}, 2) == {1: [], 2: []}
    with pytest.raises(ValueError, match="FAMILY_SIZE"):
        resample({1: s}, 2)
