"""Observation-driven research baseline, with explicit absent execution authority."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
import hashlib
import json

from futures_agent_os.reference_market_data.event_quote_retention import (
    EventQuoteJournal,
    EventLink,
    QuoteSample,
    RollingQuoteBuffer,
)


from .tqsdk_quotes import TqQuoteFact


class RamResearchPilot:
    """Keep ordinary quotes in RAM; retain reasons only on decision transitions.

    This unqualified quote-imbalance baseline is research, not an activated
    strategy. A signal cannot manufacture a plan, simulation order or fill.
    """

    def __init__(
        self,
        journal: EventQuoteJournal,
        *,
        started_at: datetime,
        decision_interval_seconds: int = 60,
        source_grant_refs: dict[str, str] | None = None,
        max_contracts: int = 4,
    ) -> None:
        if decision_interval_seconds < 1:
            raise ValueError("decision interval must be positive")
        self.journal = journal
        self.source_grant_refs = source_grant_refs or {}
        self.buffer = RollingQuoteBuffer(started_at=started_at, max_contracts=max_contracts)
        self.interval = timedelta(seconds=decision_interval_seconds)
        self.last_assessment: dict[str, datetime] = {}
        self.last_decision: dict[str, tuple[str, str]] = {}
        for event in journal.list_events(limit=1000):
            if event.get("event_kind") != "RESEARCH_DECISION":
                continue
            contract = event["actual_contract"]
            if contract in self.last_decision:
                continue
            basis = event["reasoning_basis"]
            if basis.get("baseline") == "quote-imbalance-research-v1":
                self.last_decision[contract] = (basis["outcome"], basis.get("proposed_direction") or basis["reason"])

    def observe(self, fact: TqQuoteFact) -> dict[str, Any] | None:
        accepted = self.buffer.observe(
            QuoteSample(
                actual_contract=fact.actual_contract,
                source_at=fact.source_time,
                available_at=fact.acquired_at,
                values={k: v for k, v in fact.to_dict().items() if k != "acquired_at"},
                source_ref=fact.source_ref,
            )
        )
        if not accepted:
            return None
        previous = self.last_assessment.get(fact.actual_contract)
        if previous is not None and fact.acquired_at - previous < self.interval:
            return None
        self.last_assessment[fact.actual_contract] = fact.acquired_at
        total_size = fact.bid_size + fact.ask_size
        if total_size <= 0:
            return None
        imbalance = (fact.bid_size - fact.ask_size) / total_size
        threshold = Decimal("0.20")
        if abs(imbalance) < threshold:
            outcome, reason = "NO_TRADE", "INSUFFICIENT_QUOTE_IMBALANCE"
            explanation = "盘口买卖量差异低于研究基线20%阈值，没有形成方向信号。"
        else:
            outcome, reason = "DEFER", "LIVE_OWNER_AUTHORITY_NOT_CONFIGURED"
            explanation = "盘口出现方向信号；本试点没有已批准策略与当前交易日日期化日历执行入口；已有部分合约规则不构成完整执行许可，因此未创建模拟订单。"
        signature = outcome, ("LONG" if imbalance > 0 else "SHORT") if outcome == "DEFER" else reason
        if self.last_decision.get(fact.actual_contract.upper()) == signature:
            return None
        basis = {
            "mode": "LIVE_SOURCE_RESEARCH_ONLY",
            "baseline": "quote-imbalance-research-v1",
            "outcome": outcome,
            "reason": reason,
            "explanation": explanation,
            "imbalance": str(imbalance),
            "minimum_imbalance": str(threshold),
            "proposed_direction": ("LONG" if imbalance > 0 else "SHORT") if outcome == "DEFER" else None,
            "source_quote": fact.to_dict(),
            "real_order_routing": False,
            "simulation_order_created": False,
            "execution_authority": False,
            "limitations": [
                "single-top-of-book research baseline is not a validated trading strategy",
                "no claim that live simulation order/fill/ledger owners have run",
            ],
        }
        event_id = "research-" + hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()
        exchange = fact.actual_contract.split(".", 1)[0].upper()
        grant_ref = self.source_grant_refs.get(f"{exchange}.{fact.variety}")
        event = self.journal.freeze(
            event_id=event_id,
            event_kind="RESEARCH_DECISION",
            event_at=fact.acquired_at,
            actual_contract=fact.actual_contract,
            reasoning_basis=basis,
            links=(EventLink("source_grant", grant_ref),) if grant_ref else (),
            buffer=self.buffer,
            window_before=timedelta(seconds=3),
        )
        self.last_decision[fact.actual_contract.upper()] = signature
        return {
            "event_id": event_id,
            "actual_contract": fact.actual_contract,
            "outcome": outcome,
            "reason": reason,
            "explanation": explanation,
            "event": event,
        }


def freeze_owner_simulation_result(
    *,
    journal,
    buffer,
    cycle,
    account,
    event_id,
    event_at,
    actual_contract,
    mode="CONTROLLED_SYNTHETIC_SCENARIO_ONLY",
    authority_refs=(),
):
    """Freeze returned owner facts as evidence, without creating business state.

    Explicit controlled/authorized labels describe the caller context. Persisted fact copies make
    this scenario explainable after restart; the journal is never an account
    recovery store or permission to reuse a plan.
    """
    from futures_agent_os.decision.trade_contracts import _canonical_value

    if mode not in {"CONTROLLED_SYNTHETIC_SCENARIO_ONLY", "AUTHORIZED_LOCAL_SIMULATION"}:
        raise ValueError("simulation evidence requires explicit supported mode")
    if mode == "AUTHORIZED_LOCAL_SIMULATION" and not authority_refs:
        raise ValueError("authorized simulation evidence requires owner authority references")
    target = actual_contract.upper()
    plan = cycle.owner.plan
    simulation = cycle.simulation
    report = simulation.report if simulation else None
    orders = [simulation.order] if simulation and simulation.order is not None else []
    fills = []
    if report is not None:
        orders.append(report.open_result.order)
        if report.exit_order is not None:
            orders.append(report.exit_order)
        fills = [fill for fill in (report.open_result.fill, report.exit_fill) if fill is not None]
    for fact in ([plan] if plan is not None else []) + orders + fills:
        if fact.instrument.upper() != target:
            raise ValueError("owner result contract differs from target event contract")
    if plan is not None and plan.account_id != account.account_id:
        raise ValueError("owner plan account differs from simulation account")
    if report is not None and report.settlement is not None and report.settlement.account_id != account.account_id:
        raise ValueError("owner settlement account differs from simulation account")
    if simulation is not None and plan is not None and simulation.risk.plan_id != plan.plan_id:
        raise ValueError("risk decision does not belong to owner plan")
    if report is not None:
        if (
            report.open_result.fill is not None
            and report.open_result.fill.order_id != report.open_result.order.order_id
        ):
            raise ValueError("entry fill does not belong to returned order")
        if report.exit_fill is not None and (
            report.exit_order is None or report.exit_fill.order_id != report.exit_order.order_id
        ):
            raise ValueError("exit fill does not belong to returned exit order")
    links = [EventLink("account", str(account.account_id))]
    if plan is not None:
        links.append(EventLink("decision", str(plan.plan_id)))
    if simulation is not None:
        links.append(EventLink("risk", str(simulation.risk.decision_id)))
    links.extend(EventLink("order", str(order.order_id)) for order in orders)
    links.extend(EventLink("fill", str(fill.fill_id)) for fill in fills)
    if report is not None and report.settlement is not None:
        links.append(EventLink("account", str(report.settlement.settlement_id)))
    account.assert_conservation()
    why = (
        "本记录是隔离的人工构造场景，不是实时行情交易。"
        if mode == "CONTROLLED_SYNTHETIC_SCENARIO_ONLY"
        else "本记录为已显式接入的本地模拟执行结果，授权引用随记录保存，不代表真实交易。"
    )
    if plan is not None:
        why += (
            f"研究提案依据：{plan.thesis}；失效条件：{plan.invalidation}。"
            f"确定性owner据此计算{plan.direction.value}方向{plan.quantity}手，入场参考价{plan.entry_price}，"
            f"止损价{plan.protection.stop_price}，最大损失{plan.protection.max_loss}。"
        )
    if simulation is not None:
        why += f"风控结果为{simulation.risk.outcome.value}，原因结果为{simulation.reason}。"
    if report is not None:
        if report.open_result.fill is not None:
            why += f"L1场景模型实际入场成交价{report.open_result.fill.price}。"
        if report.exit_fill is not None:
            why += f"确定性保护退出成交价{report.exit_fill.price}，保护结果{report.status}。"
        if report.settlement is not None:
            why += f"结算已实现盈亏{report.settlement.realized_pnl}，费用{report.settlement.fees}。"
    return journal.freeze(
        event_id=event_id,
        event_kind="SIMULATED_EPISODE",
        event_at=event_at,
        actual_contract=target,
        reasoning_basis={
            "mode": mode,
            "live_result": False,
            "authority_refs": list(authority_refs),
            "outcome": cycle.status,
            "explanation": why,
            "owner_reason": cycle.owner.reason,
            "simulation_reason": simulation.reason if simulation else None,
            "fill_model": "existing L1 synthetic bar model; no exchange fills claimed",
            "owner_fact_copies": _canonical_value(
                {
                    "proposal": cycle.proposal,
                    "plan": plan,
                    "risk": simulation.risk if simulation else None,
                    "orders": tuple(orders),
                    "fills": tuple(fills),
                    "protection": report.protective_action if report else None,
                    "settlement": report.settlement if report else None,
                    "review": cycle.review,
                }
            ),
            "fact_copy_role": "immutable scenario evidence only; not business-state recovery authority",
        },
        links=tuple(links),
        buffer=buffer,
        window_before=timedelta(seconds=3),
    )


class SelectedSimulationEvidenceSink:
    """Opt-in adapter for the normal owner cycle; caller supplies actual authority.

    Labels are declarations of the caller's existing context, never new grants.
    """

    def __init__(
        self,
        *,
        journal,
        buffer,
        account,
        event_id,
        event_at,
        actual_contract,
        mode="CONTROLLED_SYNTHETIC_SCENARIO_ONLY",
        authority_refs=(),
    ):
        if not isinstance(event_id, str) or not event_id.strip() or event_id != event_id.strip():
            raise ValueError("simulation evidence event id must be exact nonempty text")
        if any(not isinstance(ref, str) or not ref.strip() for ref in authority_refs):
            raise ValueError("authority references must be nonempty text")
        if mode not in {"CONTROLLED_SYNTHETIC_SCENARIO_ONLY", "AUTHORIZED_LOCAL_SIMULATION"}:
            raise ValueError("unsupported simulation evidence mode")
        if mode == "AUTHORIZED_LOCAL_SIMULATION" and not authority_refs:
            raise ValueError("authorized simulation evidence requires authority references")
        self.kwargs = dict(
            journal=journal,
            buffer=buffer,
            account=account,
            event_id=event_id,
            event_at=event_at,
            actual_contract=actual_contract,
            mode=mode,
            authority_refs=authority_refs,
        )

    def preflight(self, snapshot, account):
        try:
            self.kwargs["journal"].get(self.kwargs["event_id"])
        except FileNotFoundError:
            pass
        else:
            raise ValueError("simulation evidence event already exists; refusing repeated cycle effects")
        if account.account_id != self.kwargs["account"].account_id:
            raise ValueError("evidence sink account does not match cycle")
        if snapshot.rule_resolution.rule.instrument.reference_id.upper() != self.kwargs["actual_contract"].upper():
            raise ValueError("evidence sink contract does not match snapshot")
        # Validate source/window availability before any simulation account effect.
        self.kwargs["buffer"].snapshot(
            self.kwargs["actual_contract"], event_at=self.kwargs["event_at"], window_before=timedelta(seconds=3)
        )

    def persist(self, cycle, staged_account):
        kwargs = dict(self.kwargs)
        kwargs["account"] = staged_account
        freeze_owner_simulation_result(cycle=cycle, **kwargs)
