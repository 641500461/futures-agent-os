"""Owner-approved local simulation adapter; no external order routing."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Protocol
from copy import deepcopy
from threading import RLock

from futures_agent_os.accounting_settlement import SimulationAccount
from futures_agent_os.decision import (
    Order,
    OrderStatus,
    RiskDecision,
    RiskDecisionOutcome,
    TradePlan,
    StopPolicy,
)
from futures_agent_os.execution_simulation import EngineResult, L1Bar, SimulationEngine
from futures_agent_os.execution_simulation.manual_shadow import ManualShadowReport, run_manual_shadow_episode
from futures_agent_os.learning_review import (
    DecisionJournal,
    DecisionJournalEntry,
    JournalPhase,
    PostTradeReviewer,
    Reflection,
    ReviewQuality,
    SourceEvent,
    TradeEpisode,
    TradeReview,
)
from futures_agent_os.agent_orchestration import (
    AgentRoleId,
    AgentTaskEnvelope,
    ArtifactKind,
    CATALOG_VERSION,
    StrategyAgentResult,
    TriggerSource,
    definition_for,
)
from futures_agent_os.reference_market_data import MarketSnapshot, SnapshotPurpose
from futures_agent_os.portfolio_risk import RiskConstitution, RiskEngine
from futures_agent_os.shared_kernel import EntityId, RecordedAt, TraceContext, canonical_sha256

from .tqsdk_owner_gate import OwnerPlanPolicy, OwnerPlanResult, owner_materialize_trade_plan
from .tqsdk_strategy_agent import TqQuoteStrategyAgent, TqQuoteStrategyPolicy, snapshot_artifact_ref


@dataclass(frozen=True, slots=True)
class OwnerSimulationResult:
    status: str
    reason: str
    risk: RiskDecision
    order: Order | None
    report: ManualShadowReport | None


@dataclass(frozen=True, slots=True)
class SimulationReviewResult:
    episode: TradeEpisode
    review: TradeReview
    reflection: Reflection
    journal_entries: tuple[DecisionJournalEntry, ...]


@dataclass(frozen=True, slots=True)
class TqSimulationCycleResult:
    """One complete snapshot-to-review cycle with no external order route."""

    task: AgentTaskEnvelope
    proposal: StrategyAgentResult
    owner: OwnerPlanResult
    simulation: OwnerSimulationResult | None
    review: SimulationReviewResult | None
    status: str


class SimulationEvidenceSink(Protocol):
    """Explicit optional event evidence; does not grant execution authority."""

    def preflight(self, snapshot: MarketSnapshot, account: SimulationAccount) -> None: ...
    def persist(self, cycle: TqSimulationCycleResult, staged_account: SimulationAccount) -> None: ...


_SELECTED_CYCLE_LOCK = RLock()


def run_tq_simulation_cycle(
    snapshot: MarketSnapshot,
    *,
    account_id: EntityId,
    constitution: RiskConstitution,
    account: SimulationAccount,
    open_bar: L1Bar,
    exit_bar: L1Bar,
    journal: DecisionJournal,
    now: RecordedAt,
    strategy_policy: TqQuoteStrategyPolicy = TqQuoteStrategyPolicy(),
    owner_policy: OwnerPlanPolicy = OwnerPlanPolicy(),
    evidence_sink: SimulationEvidenceSink | None = None,
) -> TqSimulationCycleResult:
    """Run the deterministic Agent-owner-simulation-review handoff.

    The strategy agent can emit only a bounded proposal. The owner and
    RiskEngine remain the only path to a local simulated order; no connector
    or real-money authority is available from this function.
    """

    if not isinstance(snapshot, MarketSnapshot):
        raise TypeError("TqSdk simulation cycle requires a MarketSnapshot")
    if snapshot.intended_purpose is not SnapshotPurpose.EXECUTION:
        raise ValueError("TqSdk simulation cycle requires an execution-purpose snapshot")
    eligibility = snapshot.eligible_for(SnapshotPurpose.EXECUTION)
    if eligibility is not None:
        raise ValueError(f"TqSdk simulation snapshot is not execution eligible: {eligibility.message}")
    if not isinstance(account_id, EntityId) or account_id.namespace != "simulation_account":
        raise ValueError("TqSdk simulation cycle requires a simulation_account identity")
    if not isinstance(constitution, RiskConstitution) or not isinstance(account, SimulationAccount):
        raise TypeError("TqSdk simulation cycle requires typed risk and account values")
    if not isinstance(open_bar, L1Bar) or not isinstance(exit_bar, L1Bar):
        raise TypeError("TqSdk simulation cycle requires L1 bars")
    if not isinstance(journal, DecisionJournal) or not isinstance(now, RecordedAt):
        raise TypeError("TqSdk simulation cycle requires a journal and RecordedAt")

    if evidence_sink is not None:
        # This opt-in path is limited to isolated in-memory owners. A single
        # process lock serializes all enabled entry calls, including same IDs.
        # No provider/production account adapter is accepted.
        if type(account) is not SimulationAccount or type(journal) is not DecisionJournal:
            raise TypeError("selected evidence supports exact isolated in-memory owners only")
        with _SELECTED_CYCLE_LOCK, account._lock, journal._lock:
            evidence_sink.preflight(snapshot, account)
            staged_account = SimulationAccount.restore(deepcopy(account.snapshot()))
            staged_journal = DecisionJournal(journal.journal_id, journal.projection_version)
            staged_journal.__dict__.update(deepcopy({k: v for k, v in journal.__dict__.items() if k != "_lock"}))
            result = run_tq_simulation_cycle(
                snapshot,
                account_id=account_id,
                constitution=constitution,
                account=staged_account,
                open_bar=open_bar,
                exit_bar=exit_bar,
                journal=staged_journal,
                now=now,
                strategy_policy=strategy_policy,
                owner_policy=owner_policy,
            )
            # Prepare detached publication before I/O, so copy failures cannot
            # leave durable evidence followed by a normal publication error.
            account_publication = deepcopy({k: v for k, v in staged_account.__dict__.items() if k != "_lock"})
            journal_publication = deepcopy({k: v for k, v in staged_journal.__dict__.items() if k != "_lock"})
            evidence_sink.persist(result, staged_account)
            account.__dict__.update(account_publication)
            journal.__dict__.update(journal_publication)
            return result

    evidence = snapshot_artifact_ref(snapshot)
    cycle_key = f"tqsdk-cycle:{snapshot.snapshot_id}:{now.value.isoformat()}"
    correlation_id = EntityId.deterministic("correlation", cycle_key)
    task = AgentTaskEnvelope(
        EntityId.deterministic("agent_task", cycle_key),
        EntityId.deterministic("session", cycle_key),
        correlation_id,
        TraceContext(correlation_id, EntityId.deterministic("trace", cycle_key)),
        AgentRoleId.STRATEGY.value,
        CATALOG_VERSION,
        "assess the certified TqSdk quote snapshot",
        "produce one bounded strategy candidate",
        (TriggerSource.MARKET,),
        (evidence,),
        (),
        ("market_snapshot",),
        definition_for(AgentRoleId.STRATEGY.value).budget,
        (ArtifactKind.STRATEGY_CANDIDATE,),
        snapshot.as_of,
        RecordedAt.from_datetime(snapshot.as_of.value + timedelta(seconds=30)),
    )
    proposal = TqQuoteStrategyAgent(strategy_policy).propose(task, snapshot)
    owner = owner_materialize_trade_plan(
        proposal,
        snapshot,
        account_id=account_id,
        now=now,
        policy=owner_policy,
    )
    if owner.plan is None:
        return TqSimulationCycleResult(task, proposal, owner, None, None, owner.reason)
    simulation = simulate_owner_plan(
        owner.plan,
        constitution=constitution,
        account=account,
        open_bar=open_bar,
        exit_bar=exit_bar,
        now=now,
    )
    if simulation.status != "SIMULATION_COMPLETED":
        return TqSimulationCycleResult(task, proposal, owner, simulation, None, simulation.status)
    review = review_simulation_episode(simulation, owner.plan, journal=journal, projected_at=now)
    return TqSimulationCycleResult(task, proposal, owner, simulation, review, "SIMULATION_REVIEWED")


def simulate_owner_plan(
    plan: TradePlan,
    *,
    constitution: RiskConstitution,
    account: SimulationAccount,
    open_bar: L1Bar,
    exit_bar: L1Bar,
    now: RecordedAt,
) -> OwnerSimulationResult:
    """Run one owner-approved plan through local fill/protection/settlement."""

    if not isinstance(plan, TradePlan) or not isinstance(constitution, RiskConstitution):
        raise TypeError("simulation requires a TradePlan and RiskConstitution")
    if not isinstance(account, SimulationAccount) or not isinstance(open_bar, L1Bar) or not isinstance(exit_bar, L1Bar):
        raise TypeError("simulation requires SimulationAccount and L1 bars")
    if not isinstance(now, RecordedAt):
        raise TypeError("simulation requires a RecordedAt")
    if account.account_id != plan.account_id:
        raise ValueError("simulation account does not match TradePlan account")
    risk = RiskEngine(constitution).decide(
        plan,
        decision_id=EntityId.deterministic("risk_decision", f"simulation:{plan.plan_hash}"),
        now=now,
        data_quality=Decimal("1"),
    )
    if risk.outcome not in {RiskDecisionOutcome.APPROVE, RiskDecisionOutcome.MODIFY}:
        return OwnerSimulationResult("RISK_REJECTED", "RISK_NOT_APPROVED", risk, None, None)
    if risk.approved_quantity != plan.quantity:
        return OwnerSimulationResult("RISK_REJECTED", "RISK_QUANTITY_CHANGED", risk, None, None)

    execution_plan_id = EntityId.deterministic("execution_plan", f"local-simulation:{plan.plan_hash}")
    order = Order(
        EntityId.deterministic("order", str(execution_plan_id)),
        execution_plan_id,
        plan.instrument,
        plan.direction,
        risk.approved_quantity,
        OrderStatus.WORKING,
        created_at=now,
        source_ref="local-simulation:owner-approved",
    )
    probe = SimulationAccount.restore(account.snapshot())
    preview: EngineResult = SimulationEngine().execute_l1(order, open_bar, probe, now=now)
    if preview.fill is None:
        return OwnerSimulationResult("NO_ENTRY_FILL", "NO_ENTRY_FILL", risk, order, None)
    position_lot = probe.state.lots[-1]
    stop_policy = StopPolicy(
        EntityId.deterministic("stop_policy", str(plan.plan_id)),
        position_lot.lot_id,
        plan.protection.stop_price,
        plan.protection.max_loss,
        protection_mandate_id=None,
        created_at=now,
        source_ref="local-simulation:owner-approved",
    )
    report = run_manual_shadow_episode(
        order,
        account,
        open_bar=open_bar,
        exit_bar=exit_bar,
        stop_policy=stop_policy,
        now=now,
    )
    if report.exit_fill is None or report.settlement is None:
        return OwnerSimulationResult("SIMULATION_INCOMPLETE", report.status, risk, order, report)
    return OwnerSimulationResult("SIMULATION_COMPLETED", report.status, risk, order, report)


def review_simulation_episode(
    simulation: OwnerSimulationResult,
    plan: TradePlan,
    *,
    journal: DecisionJournal,
    projected_at: RecordedAt,
) -> SimulationReviewResult:
    """Publish exact decision/execution/accounting facts into review and Journal."""

    if not isinstance(simulation, OwnerSimulationResult) or not isinstance(plan, TradePlan):
        raise TypeError("simulation review requires an OwnerSimulationResult and TradePlan")
    if not isinstance(journal, DecisionJournal) or not isinstance(projected_at, RecordedAt):
        raise TypeError("simulation review requires DecisionJournal and RecordedAt")
    report = simulation.report
    if simulation.status != "SIMULATION_COMPLETED" or report is None:
        raise ValueError("simulation review requires a completed episode")
    if report.open_result.fill is None or report.exit_fill is None or report.settlement is None:
        raise ValueError("simulation review requires entry, exit and settlement facts")
    correlation_id = EntityId.deterministic("correlation", f"simulation-review:{plan.plan_id}")
    sources = (
        SourceEvent(
            EntityId.deterministic("source_event", f"decision:{plan.plan_id}"),
            "local_simulation",
            1,
            "decision",
            plan.created_at,
            plan.created_at,
            plan.plan_hash,
            correlation_id,
        ),
        SourceEvent(
            EntityId.deterministic("source_event", f"execution:{report.open_result.fill.fill_id}"),
            "local_simulation",
            1,
            "execution",
            report.open_result.fill.filled_at,
            report.open_result.fill.filled_at,
            canonical_sha256(
                {
                    "fill_id": str(report.open_result.fill.fill_id),
                    "order_id": str(report.open_result.fill.order_id),
                    "price": str(report.open_result.fill.price),
                    "quantity": str(report.open_result.fill.quantity),
                }
            ),
            correlation_id,
        ),
        SourceEvent(
            EntityId.deterministic("source_event", f"accounting:{report.settlement.settlement_id}"),
            "local_simulation",
            1,
            "accounting",
            report.settlement.recorded_at,
            report.settlement.recorded_at,
            canonical_sha256(
                {
                    "settlement_id": str(report.settlement.settlement_id),
                    "cash_delta": str(report.settlement.cash_delta),
                    "realized_pnl": str(report.settlement.realized_pnl),
                }
            ),
            correlation_id,
        ),
    )
    episode = TradeEpisode.rebuild(
        EntityId.deterministic("trade_episode", f"simulation:{plan.plan_id}"),
        EntityId.deterministic("decision_episode", f"simulation:{plan.plan_id}"),
        sources,
    )
    reviewer = PostTradeReviewer()
    review = reviewer.review_trade_episode(
        episode=episode,
        sources=sources,
        closed=True,
        process_quality=ReviewQuality.GOOD,
        outcome_quality=ReviewQuality.GOOD if report.settlement.realized_pnl >= 0 else ReviewQuality.MIXED,
        execution_quality=ReviewQuality.GOOD,
        findings=(
            "owner recomputation and risk gate were applied",
            "protective exit and settlement completed with a flat account",
        ),
        market_path_quality=ReviewQuality.UNKNOWN,
    )
    reflection = reviewer.reflect(
        review=review,
        observation="synthetic local simulation completed through protection and settlement",
    )
    entries = tuple(
        journal.append(source, JournalPhase.POST_HOC, projected_at, episode_id=episode.episode_id) for source in sources
    )
    return SimulationReviewResult(episode, review, reflection, entries)


__all__ = [
    "OwnerSimulationResult",
    "SimulationReviewResult",
    "TqSimulationCycleResult",
    "run_tq_simulation_cycle",
    "simulate_owner_plan",
    "review_simulation_episode",
]
