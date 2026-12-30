"""A model can decline a triggered LH entry or narrow it within its original economics."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from futures_agent_os.agent_orchestration.arch_full_phase import _validate_entry_intent
from futures_agent_os.decision import ProtectionIntent, TradeAction, TradeDirection, TradePlan
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.shared_kernel import EntityId, RecordedAt


@pytest.fixture(params=list(TradeDirection))
def entry(request):
    now = datetime.now(UTC)
    created = RecordedAt.from_datetime(now - timedelta(seconds=1))
    expiry = RecordedAt.from_datetime(now + timedelta(minutes=4))
    exit_at = RecordedAt.from_datetime(now + timedelta(minutes=9))
    direction = request.param
    stop, target = (
        (Decimal(9785), Decimal(9850)) if direction == TradeDirection.LONG else (Decimal(9825), Decimal(9750))
    )
    plan = TradePlan(
        EntityId.new("trade_plan"),
        EntityId.new("simulation_account"),
        "DCE.LH2701",
        "fixture:lh",
        TradeAction.OPEN,
        direction,
        Decimal(1),
        Decimal(9800),
        ProtectionIntent(stop, Decimal(500), target, exit_at, created_at=created),
        "test entry",
        "structure broke",
        ("a" * 64,),
        "fixture:snapshot",
        expiry,
        created_at=created,
    )
    intent = FullTradeIntent(
        plan,
        Decimal(9800),
        Decimal(9800),
        Decimal(500),
        "",
        "fixture:c",
        "fixture:p",
        "fixture:r",
        ThesisInvalidationSpec("bid", "LT", stop, 1),
    )
    signal = {
        "direction": direction.value,
        "entry_lower": "9795",
        "entry_upper": "9805",
        "quantity": "1",
        "estimated_stressed_stop_loss_cny": "500",
        "stop": str(stop),
        "target": str(target),
        "exit_deadline": exit_at.value.isoformat(),
    }
    return intent, signal, now


def test_triggered_plan_accepts_narrower_band(entry):
    _validate_entry_intent(*entry)


@pytest.mark.parametrize(
    "change",
    [
        "direction",
        "quantity",
        "risk",
        "loss",
        "lower",
        "upper",
        "entry",
        "stop",
        "target",
        "late",
        "missing_exit",
        "elapsed",
    ],
)
def test_triggered_plan_rejects_changed_economics(entry, change):
    intent, signal, now = entry
    plan = intent.plan
    protection = plan.protection
    if change == "direction":
        signal = {**signal, "direction": "SHORT" if plan.direction == TradeDirection.LONG else "LONG"}
    elif change == "quantity":
        plan = replace(plan, quantity=Decimal(2))
    elif change == "risk":
        intent = replace(intent, target_risk=Decimal(501))
    elif change == "loss":
        protection = replace(protection, max_loss=Decimal(501))
    elif change == "lower":
        intent = replace(intent, entry_lower=Decimal(9790))
    elif change == "upper":
        intent = replace(intent, entry_upper=Decimal(9810))
    elif change == "entry":
        plan = replace(plan, entry_price=Decimal(9805))
    elif change == "stop":
        protection = replace(protection, stop_price=protection.stop_price + Decimal(5))
    elif change == "target":
        protection = replace(protection, take_profit_price=None)
    elif change == "late":
        protection = replace(protection, time_limit_at=RecordedAt.from_datetime(now + timedelta(minutes=10)))
    elif change == "missing_exit":
        protection = replace(protection, time_limit_at=None)
    elif change == "elapsed":
        now = protection.time_limit_at.value
    with pytest.raises(ValueError, match="FULL_PLAN_DIFFERS_FROM_TRIGGERED_ENTRY"):
        _validate_entry_intent(replace(intent, plan=replace(plan, protection=protection)), signal, now)
