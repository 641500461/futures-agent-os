"""Canonical simulation owner's durable T4-SAFE risk reduction command.

No order mutation is exposed to an Agent. A validated request tightens the
position's protection or schedules a monotonic reduction; future qualified
quotes execute through PersistentSimulation's existing fill/accounting path.
"""

from __future__ import annotations

import json
from typing import Any
from decimal import Decimal

from sqlalchemy import Connection, text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.decision import PositionLot, StopPolicy, TradeDirection
from futures_agent_os.decision.risk_reduction import RiskReductionRequest
from futures_agent_os.execution_simulation.protection import ProtectionValidator, ValidationOutcome
from futures_agent_os.reference_market_data import MarketSnapshot
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256


def request_payload(request: RiskReductionRequest) -> dict[str, Any]:
    return {
        "request_id": str(request.request_id),
        "position_id": str(request.position_id),
        "expected_position_version": request.expected_position_version,
        "target_quantity": str(request.target_quantity),
        "target_stop_price": str(request.target_stop_price) if request.target_stop_price is not None else None,
        "trigger": request.trigger.value,
        "idempotency_key": request.idempotency_key,
        "requested_at": request.requested_at.to_dict()["recorded_at"],
        "source_ref": request.source_ref,
        "version": request.version,
        "schema_version": str(request.schema_version),
    }


def apply_risk_reduction(
    connection: Connection, request: RiskReductionRequest, *, market: MarketSnapshot, now: RecordedAt
) -> dict[str, Any]:
    """Caller owns the transaction; account and position versions serialize effects."""
    if not isinstance(request, RiskReductionRequest):
        raise TypeError("owner accepts a canonical RiskReductionRequest")
    connection.execute(text("SELECT singleton FROM fao.grok_operator_control WHERE singleton FOR UPDATE"))
    owner = PersistentSimulation()
    account = owner._account(connection)
    payload = request_payload(request)
    digest = canonical_sha256(payload)
    previous = (
        connection.execute(
            text("SELECT * FROM fao.arch_risk_reduction WHERE request_key=:key"), {"key": request.idempotency_key}
        )
        .mappings()
        .one_or_none()
    )
    if previous is not None:
        if previous["request_sha256"] != digest:
            raise ValueError("risk reduction key reused with different intent")
        return dict(previous)
    raw = (
        connection.execute(
            text("SELECT * FROM fao.grok_simulation_lot WHERE lot_id=:id FOR UPDATE"), {"id": request.position_id.value}
        )
        .mappings()
        .one_or_none()
    )
    action = None
    outcome, reason = "REJECTED", "POSITION_ABSENT"
    if raw is not None:
        if request.requested_at.value > now.value:
            reason = "FUTURE_REQUEST"
        elif request.target_quantity == raw["quantity"] and request.target_stop_price in (None, raw["stop_price"]):
            reason = "NO_RISK_REDUCTION"
        else:
            owner._eligible(market, now)
            rule = market.rule_resolution.rule
            step, tick = Decimal(str(rule.minimum_order_quantity.amount)), Decimal(str(rule.tick_size.amount))
            if raw["account_id"] != account["account_id"] or raw["instrument"] != rule.instrument.reference_id:
                reason = "POSITION_MARKET_SCOPE_MISMATCH"
            elif request.target_quantity % step:
                reason = "QUANTITY_OFF_STEP"
            elif request.target_stop_price is not None and (
                request.target_stop_price % tick
                or request.target_stop_price < Decimal(str(rule.price_limits.lower_limit.amount))
                or request.target_stop_price > Decimal(str(rule.price_limits.upper_limit.amount))
            ):
                reason = "STOP_OFF_TICK_OR_LIMIT"
            elif (
                raw["exit_target_quantity"] is not None
                and raw["exit_target_quantity"] < raw["quantity"]
                and request.target_quantity > raw["exit_target_quantity"]
            ):
                reason = "PENDING_REDUCTION_RELAXATION"
            else:
                lot = PositionLot(
                    request.position_id,
                    EntityId("simulation_account", raw["account_id"]),
                    raw["instrument"],
                    TradeDirection(raw["direction"]),
                    raw["quantity"],
                    raw["average_price"],
                    RecordedAt.from_datetime(raw["opened_at"]),
                    version=raw["position_version"],
                )
                policy = StopPolicy(
                    EntityId.deterministic("stop_policy", str(request.position_id)),
                    request.position_id,
                    raw["stop_price"],
                    max(tick, abs(raw["average_price"] - raw["stop_price"])) * raw["quantity"] * raw["multiplier"],
                    created_at=lot.opened_at,
                    version=raw["position_version"],
                )
                validator = ProtectionValidator()
                validation = validator.validate(request, lot, policy, position_version=raw["position_version"], now=now)
                outcome, reason = validation.outcome.value, validation.reason
                if validation.outcome is ValidationOutcome.VALIDATED:
                    approved = validator.action(request, validation, now=now)
                    action = {
                        "action_id": str(approved.action_id),
                        "validation_id": str(validation.validation_id),
                        "position_id": str(approved.position_id),
                        "target_quantity": str(approved.target_quantity),
                        "target_stop_price": str(approved.target_stop_price) if approved.target_stop_price else None,
                        "source_ref": request.source_ref,
                        "snapshot": market.expected_content_sha256,
                    }
                    connection.execute(
                        text("""UPDATE fao.grok_simulation_lot SET
                        stop_price=coalesce(:stop,stop_price),exit_target_quantity=:target,
                        position_version=position_version+1 WHERE lot_id=:id"""),
                        {"stop": approved.target_stop_price, "target": approved.target_quantity, "id": raw["lot_id"]},
                    )
    connection.execute(
        text("""INSERT INTO fao.arch_risk_reduction
        (request_key,request_sha256,request,outcome,reason,action,recorded_at)
        VALUES (:key,:sha,CAST(:request AS jsonb),:outcome,:reason,CAST(:action AS jsonb),:now)"""),
        {
            "key": request.idempotency_key,
            "sha": digest,
            "request": json.dumps(payload),
            "outcome": outcome,
            "reason": reason,
            "action": json.dumps(action),
            "now": now.value,
        },
    )
    if outcome == "VALIDATED" and raw is not None and request.target_quantity < raw["quantity"]:
        connection.execute(
            text("""UPDATE fao.grok_simulation_order SET status='CANCELLED',
            cancel_reason='VALIDATED_RISK_REDUCTION_CANCELS_REMAINING_OPEN',reduction_request_key=:request
            WHERE order_id=(SELECT order_id FROM fao.grok_simulation_fill WHERE fill_id=:fill)
            AND status IN ('WORKING','PARTIALLY_FILLED')"""),
            {"request": request.idempotency_key, "fill": raw["source_fill_id"]},
        )
    return dict(
        connection.execute(
            text("SELECT * FROM fao.arch_risk_reduction WHERE request_key=:key"), {"key": request.idempotency_key}
        )
        .mappings()
        .one()
    )
