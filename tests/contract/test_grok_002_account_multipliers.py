"""Mixed actual contracts retain their economic multiplier after recovery."""

from decimal import Decimal

import pytest

from futures_agent_os.accounting_settlement import SimulationAccount
from futures_agent_os.decision import Fill, TradeDirection
from futures_agent_os.shared_kernel import EntityId, RecordedAt


def _fill(instrument, direction, price):
    return Fill(
        EntityId.new("fill"),
        EntityId.new("order"),
        instrument,
        direction,
        Decimal("1"),
        Decimal(price),
        Decimal("1"),
        RecordedAt.parse("2026-08-25T01:00:00Z"),
    )


def test_mixed_instrument_lots_bind_actual_multiplier_for_mark_and_close():
    account_id = EntityId.new("simulation_account")
    account = SimulationAccount(
        Decimal("10000"),
        account_id=account_id,
        strict_instrument_multipliers=True,
        instrument_multipliers={"SHFE.AG2606": Decimal("15"), "SHFE.AU2606": Decimal("1000")},
    )
    for instrument in ("SHFE.AG2606", "SHFE.AU2606"):
        account.apply_fill(
            _fill(instrument, TradeDirection.LONG, "100"), lot_id=EntityId.new("position_lot"), account_id=account_id
        )
    with pytest.raises(ValueError, match="per-instrument mark"):
        account.unrealized_pnl(Decimal("101"))
    assert account.unrealized_pnl({"SHFE.AG2606": Decimal("101"), "SHFE.AU2606": Decimal("102")}) == Decimal("2015")
    restored = SimulationAccount.restore(account.snapshot())
    restored.close(_fill("SHFE.AG2606", TradeDirection.SHORT, "101"))
    restored.close(_fill("SHFE.AU2606", TradeDirection.SHORT, "102"))
    assert restored.state.realized_pnl == Decimal("2015")
    assert restored.state.cash == Decimal("12011")  # 2015 gain, four fees
    assert restored.state.lots == ()
    restored.assert_conservation()


def test_strict_mixed_contract_account_rejects_unknown_rule_multiplier():
    account = SimulationAccount(
        Decimal("10000"), strict_instrument_multipliers=True, instrument_multipliers={"SHFE.AG2606": Decimal("15")}
    )
    with pytest.raises(ValueError, match="missing multiplier"):
        account.apply_fill(
            _fill("SHFE.AU2606", TradeDirection.LONG, "100"),
            lot_id=EntityId.new("position_lot"),
            account_id=EntityId.new("simulation_account"),
        )
