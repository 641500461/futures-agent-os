"""Deterministic, short-lived installed owner health; no operator true switch."""

from __future__ import annotations
from dataclasses import replace
from datetime import timedelta
from sqlalchemy import Connection, text
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.arch_plan_runtime import ExecutionFacts
from futures_agent_os.decision.producer_fence import binding_for_strategy, INTERNAL_PRODUCER
from futures_agent_os.shared_kernel import RecordedAt


def refresh_internal_health(c: Connection, facts: ExecutionFacts, *, strategy_ref: str) -> ExecutionFacts:
    """Called only by installed owner under control/account locks, without IO.

    Re-evaluates DB time rather than trusting caller timestamps. It neither
    creates authority nor extends Mandate/ModeBinding. A blocked result writes
    false, and an abandoned true expires in at most five seconds.
    """
    checked = RecordedAt.from_datetime(c.execute(text("SELECT clock_timestamp()")).scalar_one())
    account = facts.mandate.scope.simulation_account_id.value
    binding = binding_for_strategy(c, account, strategy_ref)
    control = (
        c.execute(text("SELECT paused,stop_token FROM fao.grok_operator_control WHERE singleton"))
        .mappings()
        .one_or_none()
    )
    service = (
        c.execute(text("SELECT status,heartbeat_at FROM fao.grok_simulation_service WHERE singleton"))
        .mappings()
        .one_or_none()
    )
    consumed = c.execute(
        text("SELECT status FROM fao.grok_simulation_market_event WHERE snapshot_id=:id AND snapshot_sha256=:sha"),
        {"id": facts.market.snapshot_id.value, "sha": facts.market.expected_content_sha256},
    ).scalar_one_or_none()
    outage = c.execute(
        text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_outage WHERE ended_at IS NULL)")
    ).scalar_one()
    healthy = bool(
        binding
        and binding["producer_id"] == INTERNAL_PRODUCER
        and binding["state"] == "ACTIVE"
        and control
        and not control["paused"]
        and control["stop_token"] is None
        and service
        and service["status"] == "RUNNING"
        and checked.value - timedelta(seconds=10) <= service["heartbeat_at"] <= checked.value
        and consumed == "CONSUMED"
        and not outage
        and facts.qualified
        and facts.mandate.is_active_at(checked)
        and facts.binding.is_active_at(checked)
        and facts.market.rule_resolution.rule.instrument.reference_id in facts.mandate.scope.instruments
        and strategy_ref in facts.mandate.scope.strategies
    )
    try:
        PersistentSimulation._eligible(facts.market, checked)
    except TypeError, ValueError:
        healthy = False
    until = checked.value + timedelta(microseconds=1)
    if healthy:
        assert service is not None
        until = min(
            checked.value + timedelta(seconds=5),
            facts.market.as_of.value + timedelta(seconds=30),
            service["heartbeat_at"] + timedelta(seconds=10),
            *(bound.value for bound in (facts.mandate.expires_at, facts.binding.expires_at) if bound is not None),
        )
        healthy = until > checked.value
    updated = c.execute(
        text("""UPDATE fao.autonomy_health_permit SET permits=:permits,valid_until_at=:until,recorded_at=:now,state_version=state_version+1
    WHERE account_id=:account AND environment_policy_ref='environment://simulation-only'"""),
        {"permits": healthy, "until": until, "now": checked.value, "account": account},
    ).rowcount
    healthy = healthy and updated == 1
    return replace(
        facts,
        health_permits=healthy,
        health_valid_until=RecordedAt.from_datetime(until) if healthy else None,
        owner_checked_at=checked,
    )
