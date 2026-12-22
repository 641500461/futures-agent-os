"""Cross-check the separate receipt validator on small transparent examples."""

from copy import deepcopy
from decimal import Decimal

import pytest

from audit import lower_mean, stress, check_path
from screen import aggregate, bootstrap
from test_screen import fake


@pytest.mark.parametrize(("side", "cost"), [(1, "19.999"), (-1, "20.001")])
def test_slippage_includes_signed_fee_change(side, cost):
    parameters = dict(
        tick_size="1",
        multiplier="10",
        fees={
            "open": {"basis": "NOTIONAL_RATE", "value": "0.0001"},
            "close_today": {"basis": "NOTIONAL_RATE", "value": "0.0002"},
        },
    )
    amount = Decimal(cost)
    trade = dict(status="CLOSED", exit="STOP", net={str(k): str(-50 - k * amount) for k in range(3)})
    stress(trade, parameters, side)
    with pytest.raises(ValueError, match="INCORRECT_PER_LEG_COST"):
        stress(trade, parameters, -side)


@pytest.mark.parametrize(
    ("field", "value"), [("drawdown_cny", "3"), ("matched", 0), ("opposite", "1"), ("daily", ["0", "0", "0"])]
)
def test_incorrect_receipt_rejected(field, value):
    rows = [fake(), fake(closed=False), fake(-55)]
    arm = "RANGE_BREAKOUT"
    result = aggregate(rows, arm, 180)
    assert check_path(rows, arm, "180", result) == ([40, 0, -55], 0)
    wrong = deepcopy(result)
    wrong[field] = value
    with pytest.raises(ValueError):
        check_path(rows, arm, "180", wrong)


def test_circular_bootstrap_restates_order_and_tail():
    series = [str(i * i - 900) for i in range(53)]
    assert lower_mean(list(map(Decimal, series))) == bootstrap(series)
    assert lower_mean([None]) is None
