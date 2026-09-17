"""Fail-closed checks for the isolated non-empty PITR rehearsal."""

from __future__ import annotations

from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest


SCRIPT = Path(__file__).parents[2] / "scripts" / "run_local_004_nonempty_pitr_drill.py"
spec = importlib.util.spec_from_file_location("run_local_004_nonempty_pitr_drill", SCRIPT)
assert spec is not None and spec.loader is not None
drill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(drill)


def _facts():
    payloads = drill._payloads()
    previous = None
    audit_rows = []
    for kind, payload in payloads.items():
        import hashlib
        import json

        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        object_id = payload[next(key for key in payload if key.endswith("_id"))]
        audit_hash = drill._audit_digest("RECOVERY_SNAPSHOT", kind, object_id, digest, previous)
        audit_rows.append(
            {
                "action": "RECOVERY_SNAPSHOT",
                "object_type": kind,
                "object_id": object_id,
                "after_sha256": digest,
                "previous_audit_sha256": previous,
                "audit_sha256": audit_hash,
            }
        )
        previous = audit_hash
    return payloads, audit_rows


def _reconcile(payloads, audit_rows):
    return drill.reconcile_non_empty_state(payloads, audit_rows, (drill.BEFORE_ID, drill.TARGET_ID), (drill.AFTER_ID,))


def test_nonempty_pitr_reconciliation_requires_all_five_gates_and_protect_only() -> None:
    payloads, audit_rows = _facts()
    checks = _reconcile(payloads, audit_rows)
    assert all(
        checks[name] == "PASS"
        for name in ("DATABASE", "LEDGER", "OPEN_ORDERS", "POSITIONS", "CONNECTOR", "AUDIT_CHAIN")
    )
    assert checks["RECOVERY_MODE"] == "PROTECT_ONLY"


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    (
        ("Order", "filled_quantity", "2"),
        ("Position", "quantity", "2"),
        ("Protection", "quantity", "0"),
        ("LedgerEntry", "cash_after", "998"),
        ("ConnectorSnapshot", "filled_quantity", "0"),
        ("Fill", "order_id", "00000000-0000-0000-0000-000000000000"),
    ),
)
def test_nonempty_pitr_rejects_business_state_drift(kind: str, field: str, value: str) -> None:
    payloads, audit_rows = _facts()
    payloads[kind][field] = value
    with pytest.raises(RuntimeError, match="reconciliation failed"):
        _reconcile(payloads, audit_rows)


def test_nonempty_pitr_rejects_audit_chain_tamper() -> None:
    payloads, audit_rows = _facts()
    altered = deepcopy(audit_rows)
    altered[3]["audit_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="audit hash chain mismatch"):
        _reconcile(payloads, altered)


def test_nonempty_pitr_rejects_post_target_restore() -> None:
    payloads, audit_rows = _facts()
    with pytest.raises(RuntimeError, match="PITR command boundary mismatch"):
        drill.reconcile_non_empty_state(
            payloads,
            audit_rows,
            (drill.BEFORE_ID, drill.TARGET_ID, drill.AFTER_ID),
            (drill.AFTER_ID,),
        )
