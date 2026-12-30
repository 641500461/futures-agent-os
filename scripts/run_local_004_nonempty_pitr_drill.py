#!/usr/bin/env python3
"""Run the isolated non-empty business-state PostgreSQL PITR drill.

The drill writes only to a temporary PostgreSQL cluster.  It deliberately
restores a partially-filled simulation order with a position, protection,
ledger fact, connector snapshot, and append-only audit chain.  Recovery is
always reported as PROTECT_ONLY; this is evidence for recovery semantics, not
permission to enable Paper, sim-prod, or real trading.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Mapping, Sequence
from uuid import UUID, uuid4

from sqlalchemy import create_engine, text

from futures_agent_os.accounting_settlement import DurableAuditLog, SimulationAccount
from futures_agent_os.decision import Fill, Order, OrderStatus, TradeDirection
from futures_agent_os.decision.postgres_repository import PostgresAutonomyRepository
from futures_agent_os.execution_simulation import DurableOrderCommandProcessor
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256


BEFORE_ID = "10000000-0000-0000-0000-000000000101"
TARGET_ID = "10000000-0000-0000-0000-000000000102"
AFTER_ID = "10000000-0000-0000-0000-000000000103"
ACCOUNT_ID = str(EntityId.deterministic("simulation_account", "local-004-account").value)
CORRELATION_ID = "30000000-0000-0000-0000-000000000101"
ORDER_ID = str(EntityId.deterministic("order", "local-004-order").value)
FILL_ID = str(EntityId.deterministic("fill", "local-004-fill").value)
POSITION_ID = str(EntityId.deterministic("position_lot", "local-004-position").value)
PROTECTION_ID = str(EntityId.deterministic("protection_mandate", "local-004-protection").value)
LEDGER_ID = str(EntityId.deterministic("ledger_entry", "local-004-ledger").value)
CONNECTOR_ID = str(EntityId.deterministic("connector_snapshot", "local-004-connector").value)

_TARGET_AT = "2026-09-18 01:00:00+00"


def _typed(namespace: str, value: str) -> EntityId:
    return EntityId(namespace, UUID(value))


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_owner_files(directory: Path) -> dict[str, str]:
    """Persist one real V2 order-command stream and accounting audit chain."""

    directory.mkdir(parents=True, exist_ok=True)
    now = RecordedAt.parse("2026-09-18T01:00:00Z")
    order = Order(
        _typed("order", ORDER_ID),
        EntityId.deterministic("execution_plan", "local-004-execution-plan"),
        "SHFE.AG.DOMINANT_OI",
        TradeDirection.LONG,
        Decimal("2"),
        OrderStatus.CREATED,
        created_at=now,
    )
    processor = DurableOrderCommandProcessor(directory / "orders.json")
    processor.register(order)
    for command_id, status in (("accepted", OrderStatus.ACCEPTED), ("working", OrderStatus.WORKING)):
        result = processor.transition(command_id, str(order.order_id), status)
        if not result.accepted:
            raise RuntimeError(f"owner order transition failed: {command_id}")
    result = processor.apply_fill("first-fill", str(order.order_id), Decimal("1"))
    if not result.accepted or result.order is None or result.order.status is not OrderStatus.PARTIALLY_FILLED:
        raise RuntimeError("owner partial fill failed")
    fill = Fill(
        _typed("fill", FILL_ID),
        _typed("order", ORDER_ID),
        order.instrument,
        order.direction,
        Decimal("1"),
        Decimal("100"),
        Decimal("1"),
        now,
    )
    audit = DurableAuditLog(directory / "audit.json")
    audit.append(
        "PROTECTION",
        _typed("position_lot", POSITION_ID),
        {"position_id": POSITION_ID, "quantity": "1", "stop_price": "95"},
        now,
    )
    audit.append("FILL", _typed("simulation_account", ACCOUNT_ID), fill, now)
    account = SimulationAccount(Decimal("1000"), account_id=_typed("simulation_account", ACCOUNT_ID))
    audit.replay(account, account_id=_typed("simulation_account", ACCOUNT_ID))
    if not audit.verify() or account.state.cash != Decimal("999") or len(account.state.lots) != 1:
        raise RuntimeError("owner audit replay failed before backup")
    return {name: _file_hash(directory / name) for name in ("orders.json", "audit.json")}


def _create_active_authority(database_url: str) -> dict[str, str]:
    """Issue a real, unconsumed mandate basis/reservation/receipt in the drill DB."""

    engine = create_engine(database_url)
    repo = PostgresAutonomyRepository()
    ids = {
        name: uuid4() for name in ("account", "mandate", "binding", "plan", "basis", "reservation", "receipt", "nonce")
    }
    hashes = {
        name: character * 64
        for name, character in {
            "scope": "c",
            "mandate": "4",
            "binding": "3",
            "runs": "2",
            "plan": "a",
            "basis": "d",
            "constitution": "e",
            "reservation": "f",
            "snapshot": "1",
        }.items()
    }
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=20)
    scope = {
        "account_id": str(ids["account"]),
        "instruments": ["I"],
        "strategies": ["trend"],
        "sessions": ["DAY"],
        "actions": ["OPEN"],
        "quantity_ceiling": "2",
    }
    try:
        with engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO fao.simulation_autonomy_mandate
                (mandate_id,version,status,simulation_account_id,environment,scope,scope_sha256,
                 risk_policy_ref,notification_policy_ref,escalation_policy_ref,expires_at,recorded_by,authority_sha256)
                VALUES (:mandate,1,'ACTIVE',:account,'test',CAST(:scope AS jsonb),:scope_hash,
                        'risk://v1','notification://v1','escalation://v1',:expires,'user:local-004',:mandate_hash)"""),
                {
                    "mandate": ids["mandate"],
                    "account": ids["account"],
                    "scope": json.dumps(scope),
                    "scope_hash": hashes["scope"],
                    "expires": expires,
                    "mandate_hash": hashes["mandate"],
                },
            )
            connection.execute(
                text("""INSERT INTO fao.autonomy_mode_binding
                (binding_id,version,mode,binding_status,account_id,mandate_id,mandate_version,
                 run_versions_sha256,binding_sha256,scope_snapshot,scope_sha256,qualified_artifact_ref,expires_at)
                VALUES (:binding,1,'AUTONOMOUS_SIMULATION','ACTIVE',:account,:mandate,1,
                        :runs,:binding_hash,CAST(:scope AS jsonb),:scope_hash,'qualification://local-004',:expires)"""),
                {
                    "binding": ids["binding"],
                    "account": ids["account"],
                    "mandate": ids["mandate"],
                    "runs": hashes["runs"],
                    "binding_hash": hashes["binding"],
                    "scope": json.dumps(scope),
                    "scope_hash": hashes["scope"],
                    "expires": expires,
                },
            )
            connection.execute(
                text("""INSERT INTO fao.risk_budget_authority
                (account_id,constitution_ref,constitution_version,constitution_sha256,ceiling)
                VALUES (:account,'risk://v1',1,:hash,100)"""),
                {"account": ids["account"], "hash": hashes["constitution"]},
            )
            connection.execute(
                text("""INSERT INTO fao.autonomy_health_permit
                (account_id,environment_policy_ref,permits,valid_until_at)
                VALUES (:account,'environment://simulation-only',TRUE,:expires)"""),
                {"account": ids["account"], "expires": expires},
            )
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_runtime"))
            basis = repo.issue_mandate_basis(
                connection,
                basis_id=ids["basis"],
                mandate_id=ids["mandate"],
                mandate_version=1,
                plan_id=ids["plan"],
                plan_version=1,
                plan_sha256=hashes["plan"],
                account_id=ids["account"],
                instrument_id="I",
                strategy_id="trend",
                session_id="DAY",
                action="OPEN",
                quantity=Decimal("1"),
                mandate_sha256=hashes["mandate"],
                scope_sha256=hashes["scope"],
                basis_sha256=hashes["basis"],
                expires_at=expires - timedelta(minutes=1),
                now=now,
                actor="service:local-004",
            )
            if basis != ids["basis"]:
                raise RuntimeError("active authority basis was not issued")
            if not repo.reserve_risk_budget(
                connection,
                reservation_id=ids["reservation"],
                reservation_sha256=hashes["reservation"],
                account_id=ids["account"],
                plan_id=ids["plan"],
                plan_version=1,
                plan_sha256=hashes["plan"],
                instrument_id="I",
                strategy_id="trend",
                session_id="DAY",
                basis_id=ids["basis"],
                basis_sha256=hashes["basis"],
                constitution_ref="risk://v1",
                constitution_version=1,
                constitution_sha256=hashes["constitution"],
                risk_dimensions={"instrument": "I"},
                quantity=Decimal("1"),
                worst_case_loss=Decimal("10"),
                margin=Decimal("2"),
                expires_at=expires - timedelta(minutes=2),
                now=now,
            ):
                raise RuntimeError("active risk reservation was not issued")
            receipt = repo.issue_receipt(
                connection,
                receipt_id=ids["receipt"],
                nonce=ids["nonce"],
                basis_id=ids["basis"],
                basis_sha256=hashes["basis"],
                reservation_id=ids["reservation"],
                reservation_sha256=hashes["reservation"],
                plan_id=ids["plan"],
                plan_version=1,
                plan_sha256=hashes["plan"],
                account_id=ids["account"],
                instrument_id="I",
                strategy_id="trend",
                session_id="DAY",
                action="OPEN",
                execution_origin="AUTONOMOUS_AGENT",
                source_sha256=hashes["mandate"],
                scope_sha256=hashes["scope"],
                snapshot_refs={
                    "market": "snapshot://local-004",
                    "as_of": now.isoformat(),
                    "expires_at": expires.isoformat(),
                },
                snapshot_sha256=hashes["snapshot"],
                run_versions_sha256=hashes["runs"],
                mode_binding_id=ids["binding"],
                mode_binding_version=1,
                mode_binding_sha256=hashes["binding"],
                constitution_ref="risk://v1",
                constitution_version=1,
                constitution_sha256=hashes["constitution"],
                expires_at=expires - timedelta(minutes=3),
                now=now,
                actor="service:local-004",
                manual_actor_ref=None,
                environment_policy_ref="environment://simulation-only",
            )
            if receipt != ids["receipt"]:
                raise RuntimeError("active gate receipt was not issued")
        return {name: str(value) for name, value in ids.items()}
    finally:
        engine.dispose()


def reconcile_recovered_authority(database_url: str, ids: Mapping[str, str]) -> dict[str, str]:
    """Quarantine recovered live authority through its owner, then reject replay."""

    engine = create_engine(database_url)
    repo = PostgresAutonomyRepository()
    try:
        with engine.begin() as connection:
            before = connection.execute(
                text("""SELECT b.basis_status,r.reservation_status,x.receipt_status
                FROM fao.authorization_basis b JOIN fao.risk_budget_reservation r ON r.basis_id=b.basis_id
                JOIN fao.autonomy_gate_receipt x ON x.reservation_id=r.reservation_id
                WHERE x.receipt_id=:receipt"""),
                {"receipt": UUID(ids["receipt"])},
            ).one()
            if before != ("ACTIVE", "HELD", "ISSUED"):
                raise RuntimeError(f"active authority did not survive PITR: {before}")
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_runtime"))
            if not repo.pause_autonomy_mode(
                connection,
                binding_id=UUID(ids["binding"]),
                binding_version=1,
                account_id=UUID(ids["account"]),
                now=datetime.now(UTC),
                actor="service:local-004",
                reason="POLICY_OR_VERSION_QUARANTINE",
                evidence_ref="evidence://local-004/pitr",
                new_binding_sha256="9" * 64,
            ):
                raise RuntimeError("recovery quarantine did not pause autonomy")
            if repo.consume_receipt_and_reservation(
                connection,
                receipt_id=UUID(ids["receipt"]),
                reservation_id=UUID(ids["reservation"]),
                nonce=UUID(ids["nonce"]),
                now=datetime.now(UTC),
            ):
                raise RuntimeError("recovered receipt/reservation permitted duplicate submit")
        with engine.begin() as connection:
            after = connection.execute(
                text("""SELECT b.basis_status,r.reservation_status,x.receipt_status
                FROM fao.authorization_basis b JOIN fao.risk_budget_reservation r ON r.basis_id=b.basis_id
                JOIN fao.autonomy_gate_receipt x ON x.reservation_id=r.reservation_id
                WHERE x.receipt_id=:receipt"""),
                {"receipt": UUID(ids["receipt"])},
            ).one()
            if after != ("STALE", "RELEASED", "STALE"):
                raise RuntimeError(f"recovery quarantine did not release all authority: {after}")
        return {
            "BEFORE_QUARANTINE": "ACTIVE_HELD_ISSUED",
            "AFTER_QUARANTINE": "STALE_RELEASED_STALE",
            "DUPLICATE_SUBMIT": "REJECTED",
        }
    finally:
        engine.dispose()


def reconcile_owner_files(
    directory: Path, expected_hashes: Mapping[str, str], payloads: Mapping[str, Mapping[str, str]]
) -> dict[str, str]:
    """Hydrate actual V2 owner files and bind their state to recovered DB facts."""

    if set(expected_hashes) != {"orders.json", "audit.json"}:
        raise RuntimeError("owner file manifest is incomplete")
    for name, expected in expected_hashes.items():
        if _file_hash(directory / name) != expected:
            raise RuntimeError(f"owner file hash mismatch: {name}")
    processor = DurableOrderCommandProcessor(directory / "orders.json")
    order = processor.get(str(_typed("order", ORDER_ID)))
    if order is None or order.status is not OrderStatus.PARTIALLY_FILLED:
        raise RuntimeError("owner order did not restore as partially filled")
    if order.quantity != Decimal(payloads["Order"]["quantity"]) or order.filled_quantity != Decimal(
        payloads["Order"]["filled_quantity"]
    ):
        raise RuntimeError("owner order differs from recovered PostgreSQL")
    if processor.last_event_sequence != 3:
        raise RuntimeError("post-target order command leaked into recovery")
    prior = processor.apply_fill("first-fill", str(order.order_id), Decimal("1"))
    if not prior.accepted or prior.event_sequence != 3 or processor.last_event_sequence != 3:
        raise RuntimeError("owner order idempotency was not recovered")
    audit = DurableAuditLog(directory / "audit.json")
    account_id = _typed("simulation_account", ACCOUNT_ID)
    account = SimulationAccount(Decimal("1000"), account_id=account_id)
    audit.replay(account, account_id=account_id)
    if not audit.verify() or len(audit.events) != 2 or len(account.state.lots) != 1:
        raise RuntimeError("owner audit/position did not restore")
    if account.state.cash != Decimal(payloads["LedgerEntry"]["cash_after"]):
        raise RuntimeError("owner accounting replay differs from recovered ledger")
    lot = account.state.lots[0]
    if lot.quantity != Decimal(payloads["Position"]["quantity"]):
        raise RuntimeError("owner position differs from recovered PostgreSQL")
    return {"ORDER_FILE": "PASS", "AUDIT_FILE": "PASS", "ACCOUNT_REPLAY": "PASS", "CROSS_STORE_BINDING": "PASS"}


def _run(arguments: list[str], *, environment: dict[str, str] | None = None) -> str:
    completed = subprocess.run(arguments, check=False, capture_output=True, text=True, env=environment)
    if completed.returncode != 0:
        raise RuntimeError(f"{Path(arguments[0]).name} failed: {completed.stderr.strip()[-2000:]}")
    return completed.stdout.strip()


def _available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def _psql(socket_directory: Path, port: int, database: str, statement: str) -> str:
    return _run(
        [
            "psql",
            "-h",
            str(socket_directory),
            "-p",
            str(port),
            "-d",
            database,
            "-v",
            "ON_ERROR_STOP=1",
            "-Atq",
            "-c",
            statement,
        ]
    )


def _configure_archiving(data_directory: Path, socket_directory: Path, archive_directory: Path, port: int) -> None:
    _run(
        [
            "pg_ctl",
            "-D",
            str(data_directory),
            "-o",
            f"-p {port} -k {socket_directory}",
            "-l",
            str(data_directory / "postgres.log"),
            "-w",
            "start",
        ]
    )
    escaped_archive = str(archive_directory).replace("'", "''")
    _psql(socket_directory, port, "postgres", "ALTER SYSTEM SET archive_mode = 'on'")
    _psql(
        socket_directory,
        port,
        "postgres",
        f"ALTER SYSTEM SET archive_command = 'test ! -f {escaped_archive}/%f && cp %p {escaped_archive}/%f'",
    )
    _run(
        ["pg_ctl", "-D", str(data_directory), "-l", str(data_directory / "postgres.log"), "-m", "fast", "-w", "restart"]
    )


def _quote(value: str) -> str:
    return value.replace("'", "''")


def _payloads() -> dict[str, dict[str, str]]:
    return {
        "Order": {
            "order_id": ORDER_ID,
            "account_id": ACCOUNT_ID,
            "instrument": "SHFE.AG.DOMINANT_OI",
            "direction": "LONG",
            "quantity": "2",
            "filled_quantity": "1",
            "status": "PARTIALLY_FILLED",
            "external_client_order_id": "local-sim-order-101",
        },
        "Fill": {
            "fill_id": FILL_ID,
            "order_id": ORDER_ID,
            "quantity": "1",
            "price": "100",
            "fee": "1",
        },
        "Position": {
            "position_id": POSITION_ID,
            "account_id": ACCOUNT_ID,
            "instrument": "SHFE.AG.DOMINANT_OI",
            "direction": "LONG",
            "quantity": "1",
        },
        "Protection": {
            "protection_id": PROTECTION_ID,
            "position_id": POSITION_ID,
            "quantity": "1",
            "status": "ACTIVE",
            "stop_price": "95",
        },
        "LedgerEntry": {
            "ledger_id": LEDGER_ID,
            "account_id": ACCOUNT_ID,
            "cash_before": "1000",
            "fee": "1",
            "cash_after": "999",
            "position_quantity": "1",
        },
        "ConnectorSnapshot": {
            "connector_id": CONNECTOR_ID,
            "external_order_id": "local-sim-order-101",
            "status": "WORKING",
            "filled_quantity": "1",
            "health": "HEALTHY",
            "source": "L1_SIMULATION",
        },
    }


def _audit_digest(action: str, object_type: str, object_id: str, after_hash: str, previous: str | None) -> str:
    return canonical_sha256(
        {
            "action": action,
            "object_type": object_type,
            "object_id": object_id,
            "after_sha256": after_hash,
            "previous_audit_sha256": previous,
        }
    )


def reconcile_non_empty_state(
    payloads: Mapping[str, Mapping[str, str]],
    audit_rows: Sequence[Mapping[str, str | None]],
    restored_command_ids: Sequence[str],
    excluded_command_ids: Sequence[str],
) -> dict[str, str]:
    """Fail-closed business-state reconciliation used by the live drill and tests."""

    required = {"Order", "Fill", "Position", "Protection", "LedgerEntry", "ConnectorSnapshot"}
    if set(payloads) != required:
        raise RuntimeError(f"non-empty PITR facts mismatch: expected {sorted(required)}, got {sorted(payloads)}")
    if tuple(restored_command_ids) != (BEFORE_ID, TARGET_ID) or AFTER_ID in restored_command_ids:
        raise RuntimeError("DATABASE reconciliation failed: PITR command boundary mismatch")
    if AFTER_ID not in excluded_command_ids:
        raise RuntimeError("DATABASE reconciliation failed: post-target command was not excluded")

    order, fill = payloads["Order"], payloads["Fill"]
    position, protection = payloads["Position"], payloads["Protection"]
    ledger, connector = payloads["LedgerEntry"], payloads["ConnectorSnapshot"]
    errors: list[str] = []
    expected_ids = {
        "Order": ("order_id", ORDER_ID),
        "Fill": ("fill_id", FILL_ID),
        "Position": ("position_id", POSITION_ID),
        "Protection": ("protection_id", PROTECTION_ID),
        "LedgerEntry": ("ledger_id", LEDGER_ID),
        "ConnectorSnapshot": ("connector_id", CONNECTOR_ID),
    }
    for kind, (field, expected_id) in expected_ids.items():
        if payloads[kind].get(field) != expected_id:
            errors.append(f"{kind} identity mismatch")
    if order.get("status") != "PARTIALLY_FILLED" or connector.get("status") != "WORKING":
        errors.append("OPEN_ORDERS or CONNECTOR status mismatch")
    if Decimal(order["quantity"]) != Decimal("2") or Decimal(order["filled_quantity"]) != Decimal("1"):
        errors.append("OPEN_ORDERS partial-fill quantity mismatch")
    if fill.get("order_id") != order.get("order_id") or protection.get("position_id") != position.get("position_id"):
        errors.append("Fill/Protection owner linkage mismatch")
    if ledger.get("account_id") != order.get("account_id") or position.get("account_id") != order.get("account_id"):
        errors.append("LEDGER/POSITIONS account linkage mismatch")
    if order["filled_quantity"] != fill["quantity"]:
        errors.append("OPEN_ORDERS fill quantity differs from Fill")
    if fill["quantity"] != position["quantity"] or position["quantity"] != protection["quantity"]:
        errors.append("POSITIONS quantity differs from Fill/Protection")
    if (
        fill["quantity"] != connector["filled_quantity"]
        or order["external_client_order_id"] != connector["external_order_id"]
    ):
        errors.append("CONNECTOR snapshot differs from local order/fill")
    if protection["status"] != "ACTIVE":
        errors.append("POSITIONS protection is not active")
    if Decimal(ledger["cash_before"]) - Decimal(ledger["fee"]) != Decimal(ledger["cash_after"]):
        errors.append("LEDGER cash conservation failed")
    if Decimal(ledger["position_quantity"]) != Decimal(position["quantity"]):
        errors.append("LEDGER position quantity differs from Position")
    expected_previous: str | None = None
    if len(audit_rows) != len(required) or {row.get("object_type") for row in audit_rows} != required:
        errors.append("audit chain does not contain exactly one row per business fact")
    for row in audit_rows:
        after_hash = str(row.get("after_sha256") or "")
        previous = row.get("previous_audit_sha256")
        kind = str(row.get("object_type") or "")
        if kind in payloads:
            payload = payloads[kind]
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            if after_hash != digest:
                errors.append("audit fact hash differs from restored payload")
        expected = _audit_digest(
            str(row["action"]), str(row["object_type"]), str(row["object_id"]), after_hash, previous
        )
        if previous != expected_previous or row.get("audit_sha256") != expected:
            errors.append("audit hash chain mismatch")
        expected_previous = str(row.get("audit_sha256"))
    if errors:
        raise RuntimeError("non-empty PITR reconciliation failed: " + "; ".join(dict.fromkeys(errors)))
    return {
        "DATABASE": "PASS",
        "LEDGER": "PASS",
        "OPEN_ORDERS": "PASS",
        "POSITIONS": "PASS",
        "CONNECTOR": "PASS",
        "AUDIT_CHAIN": "PASS",
        "RECOVERY_MODE": "PROTECT_ONLY",
    }


def _insert_command(socket_directory: Path, port: int, database: str, command_id: str, key: str) -> tuple[str, str]:
    output = _psql(
        socket_directory,
        port,
        database,
        f"""
        INSERT INTO fao.command_log(command_id, aggregate_type, aggregate_id, actor_ref, idempotency_key,
          correlation_id, payload, status, completed_at)
        VALUES ('{command_id}', 'RECOVERY_DRILL', '{ACCOUNT_ID}', 'user:local-004', '{key}',
          '{CORRELATION_ID}', '{{}}'::jsonb, 'ACCEPTED', clock_timestamp())
        RETURNING xmin::text, recorded_at::text
        """,
    )
    xid, recorded_at = output.splitlines()[-1].split("|", maxsplit=1)
    return xid, recorded_at


def _target_sql(payloads: Mapping[str, Mapping[str, str]], owner_hashes: Mapping[str, str]) -> str:
    statements = [
        "SELECT txid_current()",
        f"INSERT INTO fao.command_log(command_id,aggregate_type,aggregate_id,actor_ref,idempotency_key,correlation_id,payload,status,completed_at) VALUES ('{TARGET_ID}','RECOVERY_DRILL','{ACCOUNT_ID}','user:local-004','target-state','{CORRELATION_ID}','{{}}'::jsonb,'ACCEPTED',clock_timestamp())",
    ]
    for aggregate_type, payload in payloads.items():
        aggregate_id = payload[next(key for key in payload if key.endswith("_id"))]
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        body = _quote(json.dumps(payload, sort_keys=True, separators=(",", ":")))
        event_id = aggregate_id
        idempotency_key = _quote(f"local-004:{aggregate_type}:{aggregate_id}")
        statements.append(
            f"INSERT INTO fao.domain_event(event_id,aggregate_type,aggregate_id,aggregate_version,event_type,schema_version,correlation_id,idempotency_key,actor_ref,payload,payload_sha256,occurred_at,recorded_at) VALUES ('{event_id}','{aggregate_type}','{aggregate_id}',1,'RECOVERY_SNAPSHOT','local-004.v1','{CORRELATION_ID}','{idempotency_key}','service:local-004','{body}'::jsonb,'{digest}',TIMESTAMPTZ '{_TARGET_AT}',TIMESTAMPTZ '{_TARGET_AT}')"
        )
    manifest_id = str(EntityId.deterministic("recovery_file_manifest", "local-004-owner-files").value)
    manifest_body = _quote(json.dumps(owner_hashes, sort_keys=True, separators=(",", ":")))
    manifest_hash = hashlib.sha256(json.dumps(owner_hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    statements.append(
        f"INSERT INTO fao.domain_event(event_id,aggregate_type,aggregate_id,aggregate_version,event_type,schema_version,correlation_id,idempotency_key,actor_ref,payload,payload_sha256,occurred_at,recorded_at) VALUES ('{manifest_id}','RecoveryFileManifest','{manifest_id}',1,'RECOVERY_SNAPSHOT','local-004.v1','{CORRELATION_ID}','local-004:owner-file-manifest','service:local-004','{manifest_body}'::jsonb,'{manifest_hash}',TIMESTAMPTZ '{_TARGET_AT}',TIMESTAMPTZ '{_TARGET_AT}')"
    )
    previous: str | None = None
    for index, (aggregate_type, payload) in enumerate(payloads.items(), start=1):
        aggregate_id = payload[next(key for key in payload if key.endswith("_id"))]
        after_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        audit_hash = _audit_digest("RECOVERY_SNAPSHOT", aggregate_type, aggregate_id, after_hash, previous)
        prev_sql = "NULL" if previous is None else f"'{previous}'"
        statements.append(
            f"INSERT INTO fao.audit_event(audit_event_id,actor_ref,action,object_type,object_id,object_version,after_sha256,previous_audit_sha256,audit_sha256,correlation_id,retention_class,details,recorded_at) VALUES ('50000000-0000-0000-0000-000000000{100 + index}','service:local-004','RECOVERY_SNAPSHOT','{aggregate_type}','{aggregate_id}',1,'{after_hash}',{prev_sql},'{audit_hash}','{CORRELATION_ID}','SIMULATION', '{{}}'::jsonb,TIMESTAMPTZ '{_TARGET_AT}')"
        )
        previous = audit_hash
    statements.append("COMMIT")
    return "BEGIN; " + "; ".join(statements)


def _write_recovery_configuration(
    restore_directory: Path, socket_directory: Path, archive_directory: Path, port: int, target_xid: str
) -> None:
    restore_command = f"cp {archive_directory}/%f %p".replace("'", "''")
    socket_value = str(socket_directory).replace("'", "''")
    with (restore_directory / "postgresql.auto.conf").open("a", encoding="utf-8") as configuration:
        configuration.write(f"\nport = {port}\nunix_socket_directories = '{socket_value}'\n")
        configuration.write(f"restore_command = '{restore_command}'\nrecovery_target_xid = '{target_xid}'\n")
        configuration.write("recovery_target_inclusive = 'on'\nrecovery_target_action = 'promote'\n")
    (restore_directory / "recovery.signal").touch()


def run_drill() -> dict[str, Any]:
    required = ("initdb", "pg_ctl", "pg_basebackup", "psql", "createdb")
    missing = tuple(binary for binary in required if shutil.which(binary) is None)
    if missing:
        raise RuntimeError(f"missing PostgreSQL tools: {', '.join(missing)}")
    started_at = RecordedAt.from_datetime(datetime.now(UTC))
    payloads = _payloads()
    with tempfile.TemporaryDirectory(prefix="fao-local-004-pitr-") as temporary:
        root = Path(temporary)
        primary, base_backup, restored = root / "primary", root / "base-backup", root / "restored"
        archive, socket_directory = root / "wal-archive", root / "socket"
        owner_live, owner_target, owner_restored = root / "owner-live", root / "owner-target", root / "owner-restored"
        archive.mkdir()
        socket_directory.mkdir()
        port, database = _available_port(), "fao_local_004_drill"
        active_data_directory: Path | None = None
        try:
            _run(["initdb", "-D", str(primary), "--auth=trust", "--no-locale", "--encoding=UTF8"])
            _configure_archiving(primary, socket_directory, archive, port)
            active_data_directory = primary
            _run(["createdb", "-h", str(socket_directory), "-p", str(port), database])
            env = {
                **os.environ,
                "FAO_DATABASE_URL": f"postgresql+psycopg:///{database}?host={socket_directory}&port={port}",
            }
            _run([sys.executable, "-m", "alembic", "upgrade", "head"], environment=env)
            _insert_command(socket_directory, port, database, BEFORE_ID, "before-base-backup")
            _run(
                [
                    "pg_basebackup",
                    "-h",
                    str(socket_directory),
                    "-p",
                    str(port),
                    "-D",
                    str(base_backup),
                    "-X",
                    "stream",
                    "-c",
                    "fast",
                ]
            )
            backup_manifest_sha256 = hashlib.sha256((base_backup / "backup_manifest").read_bytes()).hexdigest()
            authority_ids = _create_active_authority(env["FAO_DATABASE_URL"])
            owner_hashes = _create_owner_files(owner_live)
            shutil.copytree(owner_live, owner_target)
            target_output = _psql(socket_directory, port, database, _target_sql(payloads, owner_hashes))
            target_xid = target_output.splitlines()[0]
            target_recorded_at = _TARGET_AT
            _insert_command(socket_directory, port, database, AFTER_ID, "after-target")
            post_target_order = DurableOrderCommandProcessor(owner_live / "orders.json").apply_fill(
                "after-target-fill", str(_typed("order", ORDER_ID)), Decimal("1")
            )
            if not post_target_order.accepted:
                raise RuntimeError("post-target owner order mutation failed")
            DurableAuditLog(owner_live / "audit.json").append(
                "POST_TARGET",
                _typed("simulation_account", ACCOUNT_ID),
                {"excluded": True},
                RecordedAt.parse("2026-09-18T01:01:00Z"),
            )
            _psql(
                socket_directory,
                port,
                database,
                f"INSERT INTO fao.domain_event(event_id,aggregate_type,aggregate_id,aggregate_version,event_type,schema_version,correlation_id,idempotency_key,actor_ref,payload,payload_sha256,occurred_at,recorded_at) VALUES ('60000000-0000-0000-0000-000000000101','Settlement','{ACCOUNT_ID}',1,'POST_TARGET','local-004.v1','{CORRELATION_ID}','local-004:post-target','service:local-004','{{\"settlement\":\"excluded\"}}'::jsonb,'{'0' * 64}',clock_timestamp(),clock_timestamp())",
            )
            archived_before = len(tuple(archive.iterdir()))
            _psql(socket_directory, port, database, "SELECT pg_switch_wal()")
            deadline = time.monotonic() + 15
            while len(tuple(archive.iterdir())) <= archived_before and time.monotonic() < deadline:
                time.sleep(0.05)
            if len(tuple(archive.iterdir())) <= archived_before:
                raise RuntimeError("WAL archive did not advance before drill timeout")
            _run(["pg_ctl", "-D", str(primary), "-m", "fast", "-w", "stop"])
            active_data_directory = None
            shutil.copytree(base_backup, restored)
            shutil.copytree(owner_target, owner_restored)
            _write_recovery_configuration(restored, socket_directory, archive, port, target_xid)
            recovery_started = time.monotonic()
            _run(["pg_ctl", "-D", str(restored), "-l", str(restored / "postgres.log"), "-w", "start"])
            active_data_directory = restored
            command_ids = tuple(
                _psql(
                    socket_directory,
                    port,
                    database,
                    "SELECT command_id::text FROM fao.command_log ORDER BY recorded_at, command_id",
                ).splitlines()
            )
            rows = _psql(
                socket_directory,
                port,
                database,
                "SELECT aggregate_type,payload::text FROM fao.domain_event WHERE aggregate_type NOT IN ('Settlement','RecoveryFileManifest') ORDER BY aggregate_type",
            ).splitlines()
            restored_payloads = {line.split("|", 1)[0]: json.loads(line.split("|", 1)[1]) for line in rows}
            manifest_body = _psql(
                socket_directory,
                port,
                database,
                "SELECT payload::text FROM fao.domain_event WHERE aggregate_type='RecoveryFileManifest'",
            )
            restored_owner_hashes = json.loads(manifest_body)
            if not isinstance(restored_owner_hashes, dict):
                raise RuntimeError("recovered owner file manifest is malformed")
            audit_rows = []
            for line in _psql(
                socket_directory,
                port,
                database,
                "SELECT action,object_type,object_id::text,after_sha256,previous_audit_sha256,audit_sha256 FROM fao.audit_event ORDER BY chain_position",
            ).splitlines():
                action, object_type, object_id, after_hash, previous, audit_hash = line.split("|", 5)
                audit_rows.append(
                    {
                        "action": action,
                        "object_type": object_type,
                        "object_id": object_id,
                        "after_sha256": after_hash,
                        "previous_audit_sha256": previous or None,
                        "audit_sha256": audit_hash,
                    }
                )
            reconciliation = reconcile_non_empty_state(restored_payloads, audit_rows, command_ids, (AFTER_ID,))
            owner_reconciliation = reconcile_owner_files(owner_restored, restored_owner_hashes, restored_payloads)
            post_target_count = int(
                _psql(
                    socket_directory,
                    port,
                    database,
                    "SELECT count(*) FROM fao.domain_event WHERE aggregate_type='Settlement'",
                )
                or "0"
            )
            if post_target_count != 0:
                raise RuntimeError("DATABASE reconciliation failed: post-target Settlement was restored")
            authority_reconciliation = reconcile_recovered_authority(env["FAO_DATABASE_URL"], authority_ids)
            active_receipts = int(
                _psql(
                    socket_directory,
                    port,
                    database,
                    "SELECT count(*) FROM fao.autonomy_gate_receipt WHERE receipt_status='ISSUED'",
                )
                or "0"
            )
            active_reservations = int(
                _psql(
                    socket_directory,
                    port,
                    database,
                    "SELECT count(*) FROM fao.risk_budget_reservation WHERE reservation_status='HELD'",
                )
                or "0"
            )
            if active_receipts or active_reservations:
                raise RuntimeError("recovery restored active Receipt/Reservation authority")
            recovered_at = RecordedAt.from_datetime(datetime.now(UTC))
            rto_seconds = Decimal(str(time.monotonic() - recovery_started))
            if rto_seconds > 3600:
                raise RuntimeError("recovery exceeded RTO policy")
            return {
                "schema": "futures-agent-os.local-004.nonempty-pitr.v1",
                "status": "PASS",
                "started_at": started_at.to_dict()["recorded_at"],
                "recovered_at": recovered_at.to_dict()["recorded_at"],
                "rto_seconds": str(rto_seconds),
                "rto_objective_seconds": 3600,
                "rpo_seconds": "0",
                "recovered_mode": "PROTECT_ONLY",
                "reconciliation": reconciliation,
                "owner_reconciliation": owner_reconciliation,
                "authority_reconciliation": authority_reconciliation,
                "restored_command_ids": command_ids,
                "excluded_post_target_command_ids": [AFTER_ID],
                "post_target_settlement_rows": post_target_count,
                "active_receipts_after_restore": active_receipts,
                "active_reservations_after_restore": active_reservations,
                "backup_manifest_sha256": backup_manifest_sha256,
                "target_transaction_id": target_xid,
                "target_command_recorded_at": target_recorded_at,
                "reconciliation_scope": "NON_EMPTY_SIMULATION_STATE",
                "isolation": "temporary PostgreSQL cluster; existing databases were not read or modified",
            }
        finally:
            if active_data_directory is not None:
                subprocess.run(
                    ["pg_ctl", "-D", str(active_data_directory), "-m", "immediate", "-w", "stop"],
                    check=False,
                    capture_output=True,
                    text=True,
                )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    if arguments.output.exists():
        parser.error("refusing to overwrite immutable drill evidence")
    result = run_drill()
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "output": str(arguments.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
