from types import SimpleNamespace as Obj
import pytest
from focus_delivery import grouping, vetoes, replacement, time_series


def test_no_negative_contracts_or_double_counting_over_year_boundaries():
    deals = {
        "2024-12-30": ("A", 41),
        "2025-01-03": ("A", 100),
        "2024-11-06": ("B", -76),
        "2024-11-07": ("C", 10),
        "2025-03-02": ("D", 200),
    }
    assert grouping(deals, None) == ["D", "A", "C"]
    assert grouping(deals, "2025") == ["A", "C"]
    days = ["2024-12-31", "2025-01-01", "2025-01-02", "2025-01-03", "2025-01-06"]
    values = [None, dict(months=["A"]), dict(months=["A"]), False, dict(months=["B"])]
    assert vetoes(days, values, ["A"], "2024") == set(days[:3])


def test_replacement_by_another_trade_in_the_same_contract_is_a_separate_effect():
    other = {"1": ("C", 33), "2": ("A", 27), "4": ("B", -14)}
    tally = replacement({"1": ("C", 33), "3": ("A", 72)}, other, {"A"})
    assert tally == dict(same=27, count=1, other=-14, removed=72)
    with pytest.raises(ValueError, match="UNCHANGED_FILL"):
        replacement({"1": ("C", 30)}, other, {"A"})


def test_realized_cash_moves_only_to_exit_with_idle_days_kept():
    orders = [Obj(end=1, priced=Obj(net=88)), Obj(end=3, priced=Obj(net=-18))]
    b = Obj(
        days=["2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03", "2025-01-06"],
        orders=orders,
        metric={"net": 70, "annual": {"2024": 88, "2025": -18}},
    )
    assert time_series(b) == [0, 88, 0, -18, 0]
    orders[0].end = 2
    with pytest.raises(ValueError, match="REALIZED_SERIES"):
        time_series(b)
