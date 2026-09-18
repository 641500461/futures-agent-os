"""Owner-approved local simulation adapter; no external order routing."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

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
from futures_agent_os.portfolio_risk import RiskConstitution, RiskEngine
from futures_agent_os.shared_kernel import EntityId, RecordedAt


@dataclass(frozen=True, slots=True)
class OwnerSimulationResult:
    status: str
    reason: str
    risk: RiskDecision
    order: Order | None
    report: ManualShadowReport | None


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


__all__ = ["OwnerSimulationResult", "simulate_owner_plan"]
