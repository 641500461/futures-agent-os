"""Deterministic owner handoff from a quote proposal into a draft TradePlan.

The owner recomputes every executable field from the PIT snapshot and
ContractRuleVersion.  Agent text, exposure, and protection preferences are
evidence only; this adapter never submits an order or reserves risk.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from futures_agent_os.agent_orchestration import StrategyAgentResult, StrategyDecision
from futures_agent_os.decision.trade_contracts import (
    ProtectionIntent,
    TradeAction,
    TradeDirection,
    TradePlan,
    V2_CONTRACT_SCHEMA,
)
from futures_agent_os.reference_market_data import MarketSnapshot, SnapshotPurpose
from futures_agent_os.shared_kernel import EntityId, RecordedAt

GROK_SIM_STRATEGY_VERSION = "grok-bot-discretionary-v1"


@dataclass(frozen=True, slots=True)
class OwnerPlanPolicy:
    stop_ticks: int = 2
    max_snapshot_age: timedelta = timedelta(seconds=30)
    strategy_ref: str = "tqsdk-q4-imbalance-v1"

    def __post_init__(self) -> None:
        if isinstance(self.stop_ticks, bool) or not isinstance(self.stop_ticks, int) or self.stop_ticks < 1:
            raise ValueError("owner plan stop_ticks must be a positive integer")
        if not isinstance(self.max_snapshot_age, timedelta) or self.max_snapshot_age <= timedelta(0):
            raise ValueError("owner plan max_snapshot_age must be positive")
        if not self.strategy_ref or any(character.isspace() for character in self.strategy_ref):
            raise ValueError("owner plan strategy_ref must be canonical")


@dataclass(frozen=True, slots=True)
class OwnerPlanResult:
    plan: TradePlan | None
    reason: str
    proposal_digest: str
    snapshot_ref: str


def owner_materialize_trade_plan(
    result: StrategyAgentResult,
    snapshot: MarketSnapshot,
    *,
    account_id: EntityId,
    now: RecordedAt,
    policy: OwnerPlanPolicy = OwnerPlanPolicy(),
) -> OwnerPlanResult:
    """Materialize a draft plan only after owner-side recomputation."""

    if not isinstance(result, StrategyAgentResult) or not isinstance(snapshot, MarketSnapshot):
        raise TypeError("owner handoff requires a StrategyAgentResult and MarketSnapshot")
    if not isinstance(account_id, EntityId) or account_id.namespace != "simulation_account":
        raise ValueError("owner handoff requires a simulation_account identity")
    if not isinstance(now, RecordedAt) or not isinstance(policy, OwnerPlanPolicy):
        raise TypeError("owner handoff requires typed time and policy")
    evidence = result.source_refs
    expected_snapshot_ref = "sha256:" + snapshot.expected_content_sha256
    if (
        len(evidence) != 1
        or evidence[0].artifact_id != snapshot.snapshot_id
        or evidence[0].content_hash != expected_snapshot_ref
    ):
        raise ValueError("owner handoff proposal evidence is not exactly the current snapshot")
    if snapshot.intended_purpose is not SnapshotPurpose.EXECUTION:
        raise ValueError("owner handoff requires an execution-purpose snapshot")
    if snapshot.eligible_for(SnapshotPurpose.EXECUTION) is not None:
        raise ValueError("owner handoff requires an eligible execution snapshot")
    if now.value < snapshot.as_of.value or now.value - snapshot.as_of.value > policy.max_snapshot_age:
        raise ValueError("owner handoff snapshot is stale at owner evaluation time")
    proposal = result.candidate if result.candidate is not None else result.draft
    if proposal is None:
        raise ValueError("owner handoff requires a strategy proposal")
    if result.draft is not None and policy.strategy_ref != GROK_SIM_STRATEGY_VERSION:
        raise ValueError("Bot direction draft requires the code-approved simulation strategy version")
    if result.candidate is not None and policy.strategy_ref == GROK_SIM_STRATEGY_VERSION:
        raise ValueError("legacy candidate cannot claim the Bot direction strategy version")
    proposal_digest = result.content_sha256()
    if result.candidate is not None and result.candidate.decision is not StrategyDecision.TRADE:
        return OwnerPlanResult(
            None, f"PROPOSAL_{result.candidate.decision.value}", proposal_digest, expected_snapshot_ref
        )

    observation = snapshot.active_observations[-1]
    rule = snapshot.rule_resolution.rule
    if observation.bid_price is None or observation.ask_price is None:
        raise ValueError("owner handoff requires a two-sided quote")
    if observation.bid_size is None or observation.ask_size is None:
        raise ValueError("owner handoff requires quote depth")
    if result.draft is not None:
        if result.draft.instrument != observation.reference_id:
            raise ValueError("draft instrument differs from exact snapshot contract")
        direction = TradeDirection(result.draft.direction)
    else:
        # Preserve the older local candidate route; Grok OPEN uses a typed draft.
        bid_size = Decimal(str(observation.bid_size.amount))
        ask_size = Decimal(str(observation.ask_size.amount))
        imbalance = (bid_size - ask_size) / (bid_size + ask_size)
        if imbalance == 0:
            raise ValueError("owner recomputation found no trade signal")
        direction = TradeDirection.LONG if imbalance > 0 else TradeDirection.SHORT
    entry = Decimal(
        str(observation.ask_price.amount if direction is TradeDirection.LONG else observation.bid_price.amount)
    )
    tick = Decimal(str(rule.tick_size.amount))
    stop = entry - tick * policy.stop_ticks if direction is TradeDirection.LONG else entry + tick * policy.stop_ticks
    if (
        stop <= 0
        or stop < Decimal(str(rule.price_limits.lower_limit.amount))
        or stop > Decimal(str(rule.price_limits.upper_limit.amount))
    ):
        raise ValueError("owner protection price is outside contract price limits")
    quantity = Decimal(str(rule.minimum_order_quantity.amount))
    max_loss = abs(entry - stop) * quantity * Decimal(str(rule.multiplier.amount))
    owner_source = "owner:bot-direction-market-priced" if result.draft is not None else "owner:tqsdk-q4-recomputed"
    plan = TradePlan(
        EntityId.deterministic("trade_plan", f"owner:{snapshot.snapshot_id}:{account_id}:{proposal_digest}"),
        account_id,
        observation.reference_id,
        policy.strategy_ref,
        TradeAction.OPEN,
        direction,
        quantity,
        entry,
        ProtectionIntent(
            stop_price=stop,
            max_loss=max_loss,
            created_at=now,
            source_ref=owner_source,
        ),
        proposal.thesis,
        proposal.invalidation,
        (snapshot.expected_content_sha256,),
        expected_snapshot_ref,
        RecordedAt.from_datetime(now.value + timedelta(seconds=30)),
        created_at=now,
        schema_version=V2_CONTRACT_SCHEMA,
        source_ref=owner_source,
    )
    return OwnerPlanResult(plan, "PLAN_DRAFTED_OWNER_RECOMPUTED", proposal_digest, expected_snapshot_ref)


__all__ = ["GROK_SIM_STRATEGY_VERSION", "OwnerPlanPolicy", "OwnerPlanResult", "owner_materialize_trade_plan"]
