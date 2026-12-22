"""Explicit ARCH007 installed configuration, reused by the market service.

Missing canonical authority or exact profile activation fails closed. This
loader cannot create mandates, activate profiles, resume control, or route live.
"""

from __future__ import annotations
import json
from pathlib import Path
from uuid import UUID
from typing import Callable, Any
from sqlalchemy import Engine, text
from futures_agent_os.adapters.arch_plan_runtime import BoundPlanRuntime, CanonicalExecutionFactsReader
from futures_agent_os.agent_orchestration.internal_runtime import InternalScheduler
from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.decision import (
    SimulationAutonomyMandate,
    AutonomyModeBinding,
    MandateScope,
    MandateStatus,
    ApprovalAction,
    AutonomyMode,
    BindingStatus,
)
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.reference_market_data import MarketSnapshot
from futures_agent_os.shared_kernel import EntityId, RecordedAt


class InstalledSchedulerGroup:
    """One installed Main scope over several exact instrument schedulers."""

    def __init__(self, schedulers: tuple[InternalScheduler, ...]) -> None:
        self.schedulers = schedulers

    @property
    def last_error(self) -> str | None:
        errors = [item.last_error for item in self.schedulers if item.last_error]
        return "; ".join(errors) if errors else None

    def tick(self, now):
        results = []
        for scheduler in self.schedulers:
            results.extend(scheduler.tick(now))
        return results

    def start(self, stop):
        for scheduler in self.schedulers:
            scheduler.start(stop)

    def market_event(self, market: MarketSnapshot, *, now: RecordedAt, record_evidence=None):
        instrument = market.rule_resolution.rule.instrument.reference_id
        matching = [scheduler for scheduler in self.schedulers if scheduler.instrument == instrument]
        if len(matching) != 1:
            raise ValueError("CURRENT_MAIN_OWNER_INSTRUMENT_UNAVAILABLE")
        return matching[0].owner.plan_owner.market_event(market, now=now, record_evidence=record_evidence)


def installed_scheduler(
    engine: Engine,
    path: Path,
    market: Callable[[str, RecordedAt], MarketSnapshot | None],
    constitution: RiskConstitution,
    *,
    calendar_events=None,
    market_projection=None,
    research_projection=None,
    record_submission_evidence=None,
    quote_path=None,
    first_schedule_delay_seconds: int = 0,
) -> InternalScheduler | InstalledSchedulerGroup:
    config = json.loads(path.read_text())
    if config.get("real_routing_enabled") is not False:
        raise ValueError("EXPLICIT_SIMULATION_CONFIG_REQUIRED")
    from futures_agent_os.agent_orchestration.simulation_watch_window import validate_new_open_watch_window

    validate_new_open_watch_window(config.get("new_open_watch_window"))
    schema = config.get("schema_version")
    if schema == "arch007-installed-runtime/2":
        instruments = config.get("instruments")
        if (
            not isinstance(instruments, list)
            or not instruments
            or any(not isinstance(item, str) or not item for item in instruments)
            or len(set(instruments)) != len(instruments)
        ):
            raise ValueError("INSTALLED_MAIN_REQUIRES_UNIQUE_EXACT_INSTRUMENTS")
        if calendar_events is None or market_projection is None:
            raise ValueError("MULTI_INSTRUMENT_MAIN_REQUIRES_CURRENT_MARKET_AND_CALENDAR")
        return InstalledSchedulerGroup(
            tuple(
                _installed_scheduler_from_config(
                    engine,
                    {**config, "instrument": instrument},
                    market,
                    constitution,
                    calendar_events=calendar_events,
                    market_projection=market_projection,
                    research_projection=research_projection,
                    record_submission_evidence=record_submission_evidence,
                    quote_path=quote_path,
                    first_schedule_delay_seconds=first_schedule_delay_seconds,
                )
                for instrument in instruments
            )
        )
    if schema != "arch007-installed-runtime/1":
        raise ValueError("EXPLICIT_SIMULATION_CONFIG_REQUIRED")
    return _installed_scheduler_from_config(
        engine,
        config,
        market,
        constitution,
        calendar_events=calendar_events,
        market_projection=market_projection,
        research_projection=research_projection,
        record_submission_evidence=record_submission_evidence,
        quote_path=quote_path,
        first_schedule_delay_seconds=first_schedule_delay_seconds,
    )


def _installed_scheduler_from_config(
    engine,
    config,
    market,
    constitution,
    *,
    calendar_events,
    market_projection,
    research_projection,
    record_submission_evidence,
    quote_path=None,
    first_schedule_delay_seconds: int = 0,
) -> InternalScheduler:
    from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions

    paths = tuple(Path(config[k]) for k in ("expert_registry", "full_phase_registry", "execution_policy"))

    def verify_versions() -> str:
        actual = runtime_versions(*paths)
        if config["qualified_run_versions"] != [actual]:
            raise ValueError("INSTALLED_RUNTIME_BUNDLE_DRIFT")
        return actual

    verify_versions()
    import hashlib

    frozen_files = tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in paths)

    def verify_frozen_files() -> None:
        if tuple(hashlib.sha256(path.read_bytes()).hexdigest() for path in paths) != frozen_files:
            raise ValueError("INSTALLED_RUNTIME_REGISTRY_CHANGED")

    account = EntityId.parse(config["account_id"])
    with engine.connect() as c:
        reference_enabled = bool(
            c.execute(text("SELECT to_regclass('fao.contract_reference_parameter') IS NOT NULL")).scalar_one()
        )
        m = (
            c.execute(
                text("SELECT * FROM fao.simulation_autonomy_mandate WHERE mandate_id=:id AND version=:version"),
                {"id": UUID(config["mandate_id"]), "version": config["mandate_version"]},
            )
            .mappings()
            .one()
        )
        b = (
            c.execute(
                text("SELECT * FROM fao.autonomy_mode_binding WHERE binding_id=:id AND version=:version"),
                {"id": UUID(config["binding_id"]), "version": config["binding_version"]},
            )
            .mappings()
            .one()
        )
    from decimal import Decimal

    if b["run_versions_sha256"] != verify_versions():
        raise ValueError("MODE_RUNTIME_BUNDLE_MISMATCH")
    scope = MandateScope(
        account,
        tuple(sorted(m["scope"]["instruments"])),
        tuple(sorted(m["scope"]["strategies"])),
        tuple(sorted(m["scope"]["sessions"])),
        frozenset(ApprovalAction(v) for v in m["scope"]["actions"]),
        Decimal(m["scope"]["quantity_ceiling"]),
        m["risk_policy_ref"],
        m["notification_policy_ref"],
        m["escalation_policy_ref"],
    )
    mandate = SimulationAutonomyMandate(
        EntityId("mandate", m["mandate_id"]),
        m["version"],
        MandateStatus(m["status"]),
        scope,
        RecordedAt.from_datetime(m["expires_at"]) if m["expires_at"] is not None else None,
        RecordedAt.from_datetime(m["created_at"]),
        m["recorded_by"],
    )
    binding = AutonomyModeBinding(
        EntityId("mode_binding", b["binding_id"]),
        b["version"],
        AutonomyMode(b["mode"]),
        BindingStatus(b["binding_status"]),
        account,
        mandate.mandate_id,
        b["mandate_version"],
        b["run_versions_sha256"],
        RecordedAt.from_datetime(b["expires_at"]) if b["expires_at"] is not None else None,
        RecordedAt.from_datetime(b["recorded_at"]),
        b["scope_sha256"],
        b["scan_policy_ref"],
        b["universe_policy_ref"],
        b["qualified_artifact_ref"],
        b["transition_reason"],
        b["transition_actor"],
        b["evidence_ref"],
    )
    if str(m["simulation_account_id"]) != str(account.value) or str(b["account_id"]) != str(account.value):
        raise ValueError("AUTHORITY_ACCOUNT_MISMATCH")
    if mandate.authorization_hash != m["authority_sha256"] or binding.binding_hash != b["binding_sha256"]:
        raise ValueError("AUTHORITY_TYPED_CONTRACT_MISMATCH")
    if (
        config["strategy_ref"] not in scope.strategies
        or constitution.ref != scope.risk_constitution_ref
        or config["instrument"] not in scope.instruments
    ):
        raise ValueError("ECONOMIC_SCOPE_MISMATCH")

    def read_market(c: Any, t: RecordedAt) -> MarketSnapshot:
        verify_frozen_files()
        latest = market(config["instrument"], t)
        if latest is None:
            raise ValueError("CURRENT_OWNER_Q4_UNAVAILABLE")
        return latest

    reader = CanonicalExecutionFactsReader(
        market_reader=read_market,
        mandate=mandate,
        binding=binding,
        constitution=constitution,
        qualified_run_versions=frozenset(config["qualified_run_versions"]),
    )

    def healthy_facts(c, t):
        from .internal_health import refresh_internal_health

        facts = reader(c, t)
        if config.get("schema_version") == "arch007-installed-runtime/2":
            from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation

            fills = PersistentSimulation().consume_snapshot(c, facts.market, t)
            if record_submission_evidence is not None:
                record_submission_evidence(
                    c, facts.market, t, {"fills": fills, "reductions": (), "selected_by": "MAIN_FULL_PLAN"}
                )
        current = refresh_internal_health(c, facts, strategy_ref=config["strategy_ref"])
        from futures_agent_os.agent_orchestration.simulation_watch_window import new_open_allowed

        # BoundPlanRuntime reads these facts with SQL clock time after acquiring
        # control/account locks. Recheck here so waiting for that lock cannot
        # carry a pre-23:00 proposal into a later opening window.
        if not new_open_allowed(config.get("new_open_watch_window"), (current.owner_checked_at or t).value):
            raise ValueError("OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED")
        return current

    from futures_agent_os.agent_orchestration import bar_review
    from futures_agent_os.agent_orchestration.simulation_watch_window import WINDOW
    from .quote_review_path import QuoteReviewPath

    execution_policy = json.loads(paths[2].read_text())
    review_only = bar_review.enabled(execution_policy)
    if review_only and (not isinstance(quote_path, QuoteReviewPath) or config.get("new_open_watch_window") != WINDOW):
        raise ValueError("SCREENED_QUOTE_REVIEW_PATH_AND_WINDOW_REQUIRED")
    owner = BoundPlanRuntime(
        engine,
        account_id=account.value,
        decision_scope=config["decision_scope"],
        config_version=config["config_version"],
        read_facts=healthy_facts,
        quote_path=quote_path if review_only else None,
    )

    def transport(request):
        binary = request.get("runner_binary")
        if not isinstance(binary, str):
            raise ValueError("PINNED_RUNNER_REQUIRED")
        return dict(OfficialCodexAppServerTransport(codex_bin=binary)(request))

    from futures_agent_os.agent_orchestration.owner_research import OwnerResearchProjection
    from futures_agent_os.agent_orchestration.research_proposals import InstalledResearchProjection

    proposals_enabled = config.get("research_proposals_enabled") is True
    bar_config = config.get("research_bars")
    installed_research = (
        InstalledResearchProjection(
            account_id=config["account_id"],
            strategy_ref=config["strategy_ref"],
            bar_config=bar_config,
            proposals_enabled=proposals_enabled,
            instrument=config["instrument"],
            decision_scope=config["decision_scope"],
        )
        if proposals_enabled or bar_config is not None
        else None
    )
    from futures_agent_os.reference_market_data.proposal_reference import read_reference

    def combined_research(connection, event, cutoff):
        result = {} if installed_research is None else installed_research(connection, event, cutoff)
        if research_projection is not None:
            result.update(research_projection(connection, event, cutoff))
        if (
            reference_enabled
            and event.instrument == config["instrument"]
            and event.decision_scope == config["decision_scope"]
        ):
            result["proposal_reference_parameters"] = read_reference(
                connection, instrument=event.instrument, decision_scope=event.decision_scope, as_of=cutoff
            )
        return result

    return InternalScheduler(
        engine,
        plan_owner=owner,
        transport=transport,
        expert_registry=Path(config["expert_registry"]),
        full_phase_registry=Path(config["full_phase_registry"]),
        execution_policy=execution_policy,
        calendar_path=Path(config["calendar_file"]),
        calendar_sha256=config["calendar_sha256"],
        account_id=account,
        decision_scope=config["decision_scope"],
        strategy_ref=config["strategy_ref"],
        instrument=config["instrument"],
        owner_projection=OwnerResearchProjection(
            account_id=account,
            decision_scope=config["decision_scope"],
            strategy_ref=config["strategy_ref"],
            constitution=constitution,
        ),
        research_projection=combined_research
        if installed_research is not None or research_projection is not None or reference_enabled
        else None,
        market_projection=market_projection,
        first_schedule_delay_seconds=first_schedule_delay_seconds,
        new_open_watch_window=config.get("new_open_watch_window"),
        calendar_events=(lambda now: calendar_events(config["instrument"], now))
        if calendar_events is not None
        else None,
    )


def fail_closed_internal_startup(engine: Engine, error: Exception) -> dict[str, object]:
    """Cognition startup failure pauses NEW_OPEN; data/protection stays running."""
    from futures_agent_os.decision.producer_fence import transition

    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE fao.grok_operator_control SET paused=true,updated_at=clock_timestamp(),request_id='arch007:internal-startup-failed' WHERE singleton"
            )
        )
        bindings = (
            c.execute(text("SELECT * FROM fao.arch_producer_binding ORDER BY account_id,decision_scope"))
            .mappings()
            .all()
        )
        records = []
        for binding in bindings:
            strategies = tuple(
                c.execute(
                    text(
                        "SELECT strategy_ref FROM fao.arch_producer_strategy WHERE account_id=:id AND decision_scope=:scope ORDER BY strategy_ref"
                    ),
                    {"id": binding["account_id"], "scope": binding["decision_scope"]},
                ).scalars()
            )
            records.append(
                transition(
                    c,
                    account_id=binding["account_id"],
                    decision_scope=binding["decision_scope"],
                    strategies=strategies,
                    expected_generation=binding["generation"],
                    producer_id=binding["producer_id"],
                    config_version=binding["config_version"],
                    state="PAUSED_NEW_OPEN",
                    evidence_ref="internal-runtime:init-failed:" + type(error).__name__,
                )
            )
    return {
        "status": "INTERNAL_RUNTIME_INIT_FAILED",
        "failure_kind": type(error).__name__,
        "new_open": "PAUSED",
        "capture_protection": "CONTINUES",
        "producer_transitions": records,
    }
