"""Operator-authorized expansion of the existing single-user simulated scope.

This port appends typed authority under canonical control/account locks. It does
not resume control, activate model registries, create risk limits or route orders.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import json
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import Connection, text

from futures_agent_os.decision import (
    ApprovalAction,
    AutonomyMode,
    AutonomyModeBinding,
    BindingStatus,
    MandateScope,
    MandateStatus,
    SimulationAutonomyMandate,
)
from futures_agent_os.decision.producer_fence import lock_account, transition
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from .scoped_activation import authority_cutoff

INSTRUMENTS = (
    "CZCE.CF701",
    "DCE.C2701",
    "DCE.I2701",
    "DCE.LH2701",
    "DCE.M2701",
    "DCE.PP2701",
    "DCE.Y2705",
    "SHFE.AU2702",
    "SHFE.CU2701",
    "SHFE.FU2701",
)
CUTOFF = "2026-12-10T16:00:00+00:00"
STANDING_INSTRUCTION = "为什么会有授权时间，把授权这一块去掉，永远都有权！"


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def append_authorized_universe(
    connection: Connection,
    config: Mapping[str, Any],
    next_config: Mapping[str, Any],
    *,
    expected_generation: int,
    now: datetime,
    qualification_ref: str,
    evidence_ref: str,
    standing_instruction: str | None = None,
) -> dict[str, Any]:
    """Append Mandate/Mode and fence the new generation; caller owns transaction.

    User authorization is this task's explicit ten-contract simulated expansion.
    This function deliberately preserves existing account, strategy, sessions,
    quantity, risk/notification/escalation policies and primary contract. The
    separate exact standing instruction appends revocable no-expiry successors;
    historical fixed-deadline rows and ordinary expansion behavior are preserved.
    """
    standing = standing_instruction is not None
    if standing:
        require(standing_instruction == STANDING_INSTRUCTION, "EXPLICIT_STANDING_OPERATOR_INSTRUCTION_REQUIRED")
        allowed = {"mandate_version", "binding_version", "config_version"}
        require(
            set(config) == set(next_config) and all(config[k] == next_config[k] for k in config if k not in allowed),
            "STANDING_AUTHORITY_ONLY_CONFIG_CHANGE_REQUIRED",
        )
    require(bool(qualification_ref) and bool(evidence_ref), "REVIEW_REFERENCES_REQUIRED")
    account = EntityId.parse(config["account_id"])
    require(
        config["decision_scope"] == next_config["decision_scope"] == "main-lh-i-simulation"
        and next_config["account_id"] == config["account_id"]
        and next_config["strategy_ref"] == config["strategy_ref"] == "grok-bot-discretionary-v1"
        and config["real_routing_enabled"] is False
        and next_config["real_routing_enabled"] is False
        and next_config["instrument"] == config["instrument"] == "DCE.LH2701"
        and set(config["instruments"]) == (set(INSTRUMENTS) if standing else {"DCE.LH2701", "DCE.I2701"})
        and tuple(sorted(next_config["instruments"])) == INSTRUMENTS
        and len(next_config["instruments"]) == 10,
        "EXACT_AUTHORIZED_SIMULATION_UNIVERSE_REQUIRED",
    )
    require(
        next_config["mandate_id"] == config["mandate_id"]
        and next_config["binding_id"] == config["binding_id"]
        and next_config["mandate_version"] == config["mandate_version"] + 1
        and next_config["binding_version"] == config["binding_version"] + 1
        and len(next_config["qualified_run_versions"]) == 1,
        "APPEND_ONLY_AUTHORITY_VERSION_REQUIRED",
    )
    lock_account(connection, account.value)
    control = (
        connection.execute(
            text("SELECT paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton")
        )
        .mappings()
        .one()
    )
    require(control["paused"] and control["fenced"], "PAUSED_STOP_FENCE_REQUIRED")
    producer = (
        connection.execute(
            text(
                "SELECT generation,state FROM fao.arch_producer_binding "
                "WHERE account_id=:id AND decision_scope=:scope FOR UPDATE"
            ),
            {"id": account.value, "scope": config["decision_scope"]},
        )
        .mappings()
        .one()
    )
    require(
        producer["generation"] == expected_generation and producer["state"] == "ACTIVE",
        "CURRENT_PRODUCER_GENERATION_REQUIRED",
    )
    until = datetime.fromisoformat(CUTOFF)
    old = dict(
        connection.execute(
            text(
                "SELECT * FROM fao.simulation_autonomy_mandate WHERE mandate_id=:id "
                "ORDER BY version DESC LIMIT 1 FOR UPDATE"
            ),
            {"id": UUID(config["mandate_id"])},
        )
        .mappings()
        .one()
    )
    mode = dict(
        connection.execute(
            text(
                "SELECT * FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1 FOR UPDATE"
            ),
            {"id": UUID(config["binding_id"])},
        )
        .mappings()
        .one()
    )
    require(old["expires_at"] == mode["expires_at"] == until, "ORIGINAL_AUTHORITY_CUTOFF_REQUIRED")
    require(
        old["version"] == config["mandate_version"] and mode["version"] == config["binding_version"],
        "CURRENT_AUTHORITY_VERSION_REQUIRED",
    )
    # Validate the exact typed historical baseline at its own admission instant.
    # Only this new explicit instruction may supersede an elapsed deadline; no
    # old row is extended or silently treated as currently effective.
    validation_now = max(old["created_at"], mode["recorded_at"]) + timedelta(microseconds=1) if standing else now
    authority_cutoff(connection, config, until, validation_now, config["qualified_run_versions"][0])
    require(set(old["scope"]["instruments"]) == set(config["instruments"]), "ORIGINAL_MANDATE_SCOPE_REQUIRED")
    scope = MandateScope(
        account,
        INSTRUMENTS,
        tuple(sorted(old["scope"]["strategies"])),
        tuple(sorted(old["scope"]["sessions"])),
        frozenset(ApprovalAction(v) for v in old["scope"]["actions"]),
        Decimal(old["scope"]["quantity_ceiling"]),
        old["risk_policy_ref"],
        old["notification_policy_ref"],
        old["escalation_policy_ref"],
    )
    recorded = RecordedAt.from_datetime(now)
    mandate = SimulationAutonomyMandate(
        EntityId("mandate", old["mandate_id"]),
        next_config["mandate_version"],
        MandateStatus.ACTIVE,
        scope,
        None if standing else RecordedAt.from_datetime(until),
        recorded,
        "user:operator",
    )
    scope_snapshot = {**old["scope"], "instruments": list(INSTRUMENTS)}
    values = {
        **old,
        "version": mandate.version,
        "scope": json.dumps(scope_snapshot),
        "scope_sha256": scope.sha256,
        "authority_sha256": mandate.authorization_hash,
        "expires_at": None if standing else until,
        "created_at": now,
        "recorded_by": "user:operator",
    }
    _append_row(connection, "fao.simulation_autonomy_mandate", values, "scope")
    typed_mode = AutonomyModeBinding(
        EntityId("mode_binding", mode["binding_id"]),
        next_config["binding_version"],
        AutonomyMode(mode["mode"]),
        BindingStatus(mode["binding_status"]),
        account,
        mandate.mandate_id,
        mandate.version,
        next_config["qualified_run_versions"][0],
        None if standing else RecordedAt.from_datetime(until),
        recorded,
        scope.sha256,
        mode["scan_policy_ref"],
        "universe://diversified-ten-contracts-20261209",
        qualification_ref,
        "USER_AUTHORIZED_STANDING_SIMULATION" if standing else "USER_AUTHORIZED_TEN_CONTRACT_SIMULATION",
        "user:operator",
        evidence_ref,
    )
    values = {
        **mode,
        "version": typed_mode.version,
        "mandate_version": mandate.version,
        "run_versions_sha256": typed_mode.run_versions_hash,
        "binding_sha256": typed_mode.binding_hash,
        "scope_snapshot": json.dumps(scope_snapshot),
        "scope_sha256": scope.sha256,
        "expires_at": None if standing else until,
        "recorded_at": now,
        "universe_policy_ref": typed_mode.universe_policy_ref,
        "qualified_artifact_ref": qualification_ref,
        "transition_reason": typed_mode.transition_reason,
        "transition_actor": "user:operator",
        "evidence_ref": evidence_ref,
    }
    _append_row(connection, "fao.autonomy_mode_binding", values, "scope_snapshot")
    return transition(
        connection,
        account_id=account.value,
        decision_scope=config["decision_scope"],
        strategies=tuple(sorted(old["scope"]["strategies"])),
        expected_generation=expected_generation,
        producer_id="internal-main",
        config_version=next_config["config_version"],
        state="PAUSED_NEW_OPEN",
        evidence_ref=evidence_ref,
    )


def _append_row(connection: Connection, table: str, values: dict[str, Any], json_field: str) -> None:
    # Table/column names are exclusively supplied by the fixed callers above.
    names = list(values)
    placeholders = [f"CAST(:{name} AS jsonb)" if name == json_field else f":{name}" for name in names]
    connection.execute(
        text(f"INSERT INTO {table}(" + ",".join(names) + ") VALUES(" + ",".join(placeholders) + ")"), values
    )
