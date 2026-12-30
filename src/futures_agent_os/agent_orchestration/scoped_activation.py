"""Explicit continuous role activation bounded by installed simulation authority.

This read-only preparation step does not renew mandates, grant execution, or
change business state. Minute-bounded research activation remains independent.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import Connection, create_engine, text

from futures_agent_os.shared_kernel import EntityId, RecordedAt
from futures_agent_os.decision import (
    SimulationAutonomyMandate,
    AutonomyModeBinding,
    MandateScope,
    MandateStatus,
    ApprovalAction,
    AutonomyMode,
    BindingStatus,
)
from .arch_shadow import digest
from .arch_experts import ExpertProfile, invoke as expert_invoke
from .arch_full_phase import FullPhaseProfile, invoke as full_invoke
from .runtime_versions import runtime_versions


def authority_cutoff(
    connection: Connection,
    config: Mapping[str, Any],
    until: datetime | None,
    now: datetime,
    bundle: str,
) -> dict[str, object]:
    """Validate exact installed SQL authority without creating or extending it."""
    account = EntityId.parse(config["account_id"]).value
    params = {"account": account, "scope": config["decision_scope"]}
    producer = (
        connection.execute(
            text("SELECT * FROM fao.arch_producer_binding WHERE account_id=:account AND decision_scope=:scope"), params
        )
        .mappings()
        .one_or_none()
    )
    strategy = (
        connection.execute(
            text(
                "SELECT strategy_ref FROM fao.arch_producer_strategy WHERE account_id=:account AND decision_scope=:scope"
            ),
            params,
        )
        .scalars()
        .all()
    )
    if (
        producer is None
        or producer["producer_id"] != "internal-main"
        or producer["config_version"] != config["config_version"]
        or config["strategy_ref"] not in strategy
    ):
        raise ValueError("ACTIVATION_INSTALLED_PRODUCER_SCOPE_REQUIRED")
    mandate = (
        connection.execute(
            text("SELECT * FROM fao.simulation_autonomy_mandate WHERE mandate_id=:id ORDER BY version DESC LIMIT 1"),
            {"id": UUID(config["mandate_id"])},
        )
        .mappings()
        .one_or_none()
    )
    binding = (
        connection.execute(
            text("SELECT * FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1"),
            {"id": UUID(config["binding_id"])},
        )
        .mappings()
        .one_or_none()
    )
    if (
        mandate is None
        or binding is None
        or mandate["version"] != config["mandate_version"]
        or binding["version"] != config["binding_version"]
        or mandate["simulation_account_id"] != account
        or binding["account_id"] != account
        or binding["mandate_id"] != mandate["mandate_id"]
        or binding["mandate_version"] != mandate["version"]
        or mandate["status"] != "ACTIVE"
        or mandate["environment"] != "sim_prod"
        or binding["binding_status"] != "ACTIVE"
        or binding["mode"] != "AUTONOMOUS_SIMULATION"
        or config["strategy_ref"] not in mandate["scope"]["strategies"]
        or config["instrument"] not in mandate["scope"]["instruments"]
        or binding["scope_sha256"] != mandate["scope_sha256"]
        or binding["scope_snapshot"] != mandate["scope"]
    ):
        raise ValueError("ACTIVATION_CURRENT_CANONICAL_AUTHORITY_REQUIRED")
    scope = MandateScope(
        EntityId.parse(config["account_id"]),
        tuple(sorted(mandate["scope"]["instruments"])),
        tuple(sorted(mandate["scope"]["strategies"])),
        tuple(sorted(mandate["scope"]["sessions"])),
        frozenset(ApprovalAction(v) for v in mandate["scope"]["actions"]),
        Decimal(mandate["scope"]["quantity_ceiling"]),
        mandate["risk_policy_ref"],
        mandate["notification_policy_ref"],
        mandate["escalation_policy_ref"],
    )
    typed_mandate = SimulationAutonomyMandate(
        EntityId("mandate", mandate["mandate_id"]),
        mandate["version"],
        MandateStatus(mandate["status"]),
        scope,
        RecordedAt.from_datetime(mandate["expires_at"]) if mandate["expires_at"] is not None else None,
        RecordedAt.from_datetime(mandate["created_at"]),
        mandate["recorded_by"],
    )
    typed_binding = AutonomyModeBinding(
        EntityId("mode_binding", binding["binding_id"]),
        binding["version"],
        AutonomyMode(binding["mode"]),
        BindingStatus(binding["binding_status"]),
        scope.simulation_account_id,
        typed_mandate.mandate_id,
        binding["mandate_version"],
        binding["run_versions_sha256"],
        RecordedAt.from_datetime(binding["expires_at"]) if binding["expires_at"] is not None else None,
        RecordedAt.from_datetime(binding["recorded_at"]),
        binding["scope_sha256"],
        binding["scan_policy_ref"],
        binding["universe_policy_ref"],
        binding["qualified_artifact_ref"],
        binding["transition_reason"],
        binding["transition_actor"],
        binding["evidence_ref"],
    )
    if (
        scope.sha256 != mandate["scope_sha256"]
        or typed_mandate.authorization_hash != mandate["authority_sha256"]
        or typed_binding.binding_hash != binding["binding_sha256"]
    ):
        raise ValueError("ACTIVATION_TYPED_AUTHORITY_MISMATCH")
    if config["qualified_run_versions"] != [bundle] or binding["run_versions_sha256"] != bundle:
        raise ValueError("ACTIVATION_INSTALLED_BUNDLE_MISMATCH")
    if (
        not typed_mandate.is_active_at(RecordedAt.from_datetime(now))
        or not typed_binding.is_active_at(RecordedAt.from_datetime(now))
        or mandate["created_at"] > now
    ):
        raise ValueError("ACTIVATION_AUTHORITY_EXPIRED_OR_NOT_CURRENT")
    bounds = [row["expires_at"] for row in (mandate, binding) if row["expires_at"] is not None]
    if until is None:
        if bounds:
            raise ValueError("ACTIVATION_STANDING_AUTHORITY_REQUIRED")
    elif until <= now or any(until > bound for bound in bounds):
        raise ValueError("ACTIVATION_EXCEEDS_AUTHORITY_CUTOFF")
    return {
        "mode": "EXPLICIT_INSTALLED_STANDING_AUTHORITY" if until is None else "EXPLICIT_INSTALLED_AUTHORITY_CUTOFF",
        "config_version": config["config_version"],
        "mandate_id": str(mandate["mandate_id"]),
        "mandate_version": mandate["version"],
        "binding_id": str(binding["binding_id"]),
        "binding_version": binding["version"],
        "run_versions_sha256": bundle,
        "authority_expires_at": min(bounds).isoformat() if bounds else None,
    }


def continuous_activation(
    *,
    active_until: str | None,
    installed_runtime: Path,
    database_url: str,
    registry: Mapping[str, Any],
    kind: str,
    account_id: str,
    decision_scope: str,
    strategy_ref: str | None,
    now: datetime,
) -> tuple[datetime | None, dict[str, object]]:
    if kind not in {"expert", "full_phase"}:
        raise ValueError("ACTIVATION_UNKNOWN_REGISTRY_KIND")
    until = datetime.fromisoformat(active_until) if active_until is not None else None
    if until is not None:
        if until.tzinfo is None:
            raise ValueError("ACTIVATION_EXPLICIT_TIMEZONE_REQUIRED")
        until = until.astimezone(UTC)
    config = json.loads(installed_runtime.read_text())
    if (
        config.get("schema_version") not in {"arch007-installed-runtime/1", "arch007-installed-runtime/2"}
        or config.get("real_routing_enabled") is not False
        or config["account_id"] != account_id
        or config["decision_scope"] != decision_scope
        or (strategy_ref is not None and config["strategy_ref"] != strategy_ref)
    ):
        raise ValueError("ACTIVATION_EXACT_INSTALLED_SIMULATION_SCOPE_REQUIRED")
    paths = [Path(config[k]) for k in ("expert_registry", "full_phase_registry", "execution_policy")]
    bundle = runtime_versions(*paths)
    for index in range(2):
        root = json.loads(paths[index].read_text())
        if index == (0 if kind == "expert" else 1) and root["profiles"] != registry["profiles"]:
            raise ValueError("ACTIVATION_CANDIDATE_PROFILES_NOT_INSTALLED")
        for role, entry in root["profiles"].items():
            q = entry["qualification"]
            if digest(q["input"]) != q["input_sha256"]:
                raise ValueError("ACTIVATION_QUALIFICATION_INPUT_CHANGED")

            def receipt(request: Mapping[str, object]) -> Mapping[str, object]:
                return dict(q["provider_receipt"])

            if index == 0:
                expert = ExpertProfile(**entry["config"])
                replay = expert_invoke(expert, q["input"], receipt)
                profile_role = expert.role
            else:
                full = FullPhaseProfile(**entry["config"])
                replay = full_invoke(full, q["input"], receipt)
                profile_role = full.role
            if replay["status"] != "COMPLETED" or replay["output"] != q["output"] or profile_role != role:
                raise ValueError("ACTIVATION_CURRENT_QUALIFICATION_RECEIPT_REQUIRED")
    engine = create_engine(database_url)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            db_now = connection.execute(text("SELECT transaction_timestamp()")).scalar_one()
            authority = authority_cutoff(connection, config, until, db_now, bundle)
            authority["validated_at"] = db_now.isoformat()
    finally:
        engine.dispose()
    return until, authority
