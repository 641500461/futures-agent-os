"""The descriptive report must reconcile owner facts and reject broken sources."""

from decimal import Decimal
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "lh_i_report", Path(__file__).resolve().parents[2] / "scripts/export_lh_i_trade_report.py"
)
assert spec is not None and spec.loader is not None
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def facts():
    entry = dict(
        fill_id="entry",
        instrument="DCE.I2701",
        direction="LONG",
        quantity=Decimal(1),
        price=Decimal(682),
        fee=Decimal("6.82"),
        multiplier=Decimal(100),
        stop_price=Decimal(681),
    )
    exits = [
        dict(
            fill_id="exit",
            instrument="DCE.I2701",
            direction="SHORT",
            quantity=Decimal(1),
            price=Decimal("678.5"),
            fee=Decimal("6.785"),
        )
    ]
    ledger = [
        dict(fill_id="entry", entry_type="FEE", amount=Decimal("-6.82")),
        dict(fill_id="exit", entry_type="FEE", amount=Decimal("-6.785")),
        dict(fill_id="exit", entry_type="REALIZED_PNL", amount=Decimal(-350)),
    ]
    return entry, exits, ledger


def test_recorded_stop_comparison_is_separate_from_actual_pnl():
    result = report.round_metrics(*facts())
    assert result["gross_pnl"] == Decimal(-350)
    assert result["fees"] == Decimal("13.605")
    assert result["net_pnl"] == Decimal("-363.605")
    assert result["stop_level_arithmetic_pnl"] == Decimal(-100)
    assert result["pnl_difference_from_recorded_stop_level"] == Decimal(-250)


@pytest.mark.parametrize("failure", ("fee", "gross", "partial", "direction"))
def test_report_rejects_incomplete_or_inconsistent_owner_facts(failure):
    entry, exits, ledger = facts()
    if failure == "fee":
        ledger.pop(0)
    elif failure == "gross":
        ledger[-1]["amount"] = Decimal(-100)
    elif failure == "partial":
        exits[0]["quantity"] = Decimal("0.5")
    else:
        exits[0]["direction"] = "LONG"
    with pytest.raises(ValueError):
        report.round_metrics(entry, exits, ledger)
