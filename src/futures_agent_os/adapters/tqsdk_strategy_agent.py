"""A bounded, proposal-only strategy adapter for certified TqSdk snapshots.

This deterministic baseline is intentionally small: it turns a two-sided quote
imbalance into a StrategyCandidate, never a TradePlan or Order.  The regular
StrategyAgent packaging contract still owns task, artifact, expiry, and
evidence lineage validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from futures_agent_os.agent_orchestration import (
    AgentTaskEnvelope,
    ArtifactKind,
    ArtifactRef,
    StrategyAgent,
    StrategyAgentResult,
    StrategyTaskSources,
)
from futures_agent_os.agent_orchestration.strategy_agent import ProtectionIntent
from futures_agent_os.reference_market_data import MarketSnapshot, SnapshotPurpose


@dataclass(frozen=True, slots=True)
class TqQuoteStrategyPolicy:
    minimum_imbalance: Decimal = Decimal("0.20")
    target_exposure: Decimal = Decimal("1")
    max_loss: Decimal = Decimal("100")

    def __post_init__(self) -> None:
        if not all(
            isinstance(value, Decimal) and value.is_finite()
            for value in (self.minimum_imbalance, self.target_exposure, self.max_loss)
        ):
            raise TypeError("quote strategy policy values must be finite Decimal values")
        if not (Decimal("0") < self.minimum_imbalance < Decimal("1")):
            raise ValueError("quote strategy minimum imbalance must be between zero and one")
        if self.target_exposure <= 0 or self.max_loss <= 0:
            raise ValueError("quote strategy exposure and max loss must be positive")


def snapshot_artifact_ref(snapshot: MarketSnapshot) -> ArtifactRef:
    if not isinstance(snapshot, MarketSnapshot):
        raise TypeError("strategy snapshot evidence requires a MarketSnapshot")
    return ArtifactRef(
        snapshot.snapshot_id,
        ArtifactKind.MARKET_SNAPSHOT,
        snapshot.schema_version,
        "sha256:" + snapshot.expected_content_sha256,
        snapshot.as_of,
        snapshot.as_of,
    )


class TqQuoteStrategyAgent:
    """Produce only a bounded StrategyCandidate from an eligible snapshot."""

    def __init__(self, policy: TqQuoteStrategyPolicy = TqQuoteStrategyPolicy()) -> None:
        self._policy = policy

    def propose(self, task: AgentTaskEnvelope, snapshot: MarketSnapshot) -> StrategyAgentResult:
        if not isinstance(task, AgentTaskEnvelope) or not isinstance(snapshot, MarketSnapshot):
            raise TypeError("quote strategy proposal requires typed task and MarketSnapshot")
        if snapshot.intended_purpose is not SnapshotPurpose.EXECUTION:
            raise ValueError("quote strategy proposal requires an execution-purpose snapshot")
        eligibility = snapshot.eligible_for(SnapshotPurpose.EXECUTION)
        if eligibility is not None:
            raise ValueError(f"quote strategy snapshot is not execution eligible: {eligibility.message}")
        evidence = snapshot_artifact_ref(snapshot)
        if task.input_artifacts != (evidence,):
            raise ValueError("quote strategy task must name exactly the snapshot artifact")
        observation = snapshot.active_observations[-1]
        if observation.bid_size is None or observation.ask_size is None:
            raise ValueError("quote strategy requires a two-sided quote")
        bid_size = Decimal(str(observation.bid_size.amount))
        ask_size = Decimal(str(observation.ask_size.amount))
        imbalance = (bid_size - ask_size) / (bid_size + ask_size)
        strategy = StrategyAgent()
        if abs(imbalance) < self._policy.minimum_imbalance:
            candidate = strategy.decide_no_trade(
                thesis="quote imbalance is below the bounded signal threshold",
                invalidation="a fresh eligible snapshot is required before reconsideration",
                evidence=(str(evidence.artifact_id),),
                reason="NO_TRADE:INSUFFICIENT_QUOTE_IMBALANCE",
            )
        else:
            direction = "LONG" if imbalance > 0 else "SHORT"
            candidate = strategy.propose(
                thesis=f"{direction} from certified two-sided quote imbalance {imbalance:.4f}",
                invalidation="quote imbalance falls below policy threshold or snapshot expires",
                evidence=(str(evidence.artifact_id),),
                target_risk=str(self._policy.max_loss),
                exit_intent="exit on invalidation or deterministic protection trigger",
                protection_intent=ProtectionIntent(
                    "quote imbalance below threshold or snapshot expiry",
                    str(self._policy.max_loss),
                ),
                target_exposure=self._policy.target_exposure,
            )
        return strategy.package(task, StrategyTaskSources((evidence,)), candidate)


__all__ = ["TqQuoteStrategyAgent", "TqQuoteStrategyPolicy", "snapshot_artifact_ref"]
