"""Construct the immutable economic subject for mandatory simulation reviews."""

from datetime import datetime
from decimal import Decimal

from futures_agent_os.decision import ProtectionIntent, TradeAction, TradeDirection, TradePlan
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from .bar_review import thesis


def from_signal(signal, account_id, snapshot, inputs) -> FullTradeIntent:
    """A draft only. Pending references cannot satisfy the stored-review verifier."""
    ids = inputs["full_plan_contract"]["proposal_identity"]
    created = RecordedAt.from_datetime(datetime.fromisoformat(snapshot["snapshot_at"]))
    direction = TradeDirection(signal["direction"])
    long = direction is TradeDirection.LONG
    stop = Decimal(signal["stop"])
    risk = Decimal(signal["estimated_stressed_stop_loss_cny"])
    lower, upper = Decimal(signal["entry_lower"]), Decimal(signal["entry_upper"])
    source = "sha256:" + inputs["candidate_sha256"]
    protection = ProtectionIntent(
        stop_price=stop,
        max_loss=risk,
        take_profit_price=Decimal(signal["target"]),
        time_limit_at=RecordedAt.from_datetime(datetime.fromisoformat(signal["exit_deadline"])),
        intent_id=EntityId.parse(ids["plan.protection.intent_id"]),
        created_at=created,
        source_ref="q4:" + snapshot["quote_records"][0]["snapshot_sha256"],
    )
    plan = TradePlan(
        plan_id=EntityId.parse(ids["plan.plan_id"]),
        account_id=account_id,
        instrument=snapshot["instrument"],
        strategy_ref=inputs["strategy_ref"],
        action=TradeAction.OPEN,
        direction=direction,
        quantity=Decimal(signal["quantity"]),
        entry_price=upper if long else lower,
        protection=protection,
        thesis=thesis(signal["strategy"]),
        invalidation="Liquidation side reaches the structural stop.",
        evidence_refs=(inputs["candidate_sha256"], inputs["snapshot"]["full_snapshot_ref"]),
        snapshot_ref="sha256:" + inputs["snapshot"]["full_snapshot_ref"],
        expires_at=RecordedAt.from_datetime(datetime.fromisoformat(signal["expires_at"])),
        created_at=created,
        source_ref=source,
    )
    return FullTradeIntent(
        plan,
        lower,
        upper,
        risk,
        "",
        "pending:critic",
        "pending:portfolio",
        "pending:risk",
        ThesisInvalidationSpec("bid" if long else "ask", "LTE" if long else "GTE", stop, 1),
    )
