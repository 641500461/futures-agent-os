"""ARCH-001 freezes shadow and notification handoff semantics for later tasks."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]


SCHEMA = json.loads((Path(__file__).parents[2] / "schemas/architecture-restoration-v1.json").read_text())
VALIDATOR = Draft202012Validator(SCHEMA, format_checker=FormatChecker())
SHA = "a" * 64
TIME = "2026-10-13T02:00:00+00:00"


def _shadow() -> dict[str, Any]:
    return {
        "contract_version": "architecture-restoration-v1",
        "record_type": "SHADOW_DECISION",
        "trigger": {
            "origin": "SCHEDULE",
            "idempotency_key": "calendar:2026-10-13:AG:night",
            "occurred_at": TIME,
            "trading_date": "2026-10-13",
            "account_id": "simulation_account_test",
            "decision_scope": "AG:strategy-v1",
        },
        "context_refs": [
            {
                "artifact_id": "market_snapshot_test",
                "content_sha256": SHA,
                "as_of": TIME,
                "purpose": "RESEARCH",
                "quality_level": "Q2_RESEARCH",
            }
        ],
        "run": {
            "workflow_run_id": "run-test",
            "main_trace_ref": "trace-test",
            "profile_id": "profile-test",
            "profile_sha256": SHA,
            "activation_binding_id": "binding-test",
            "prompt_ref": "prompt-v1",
            "toolset_ref": "toolset-v1",
            "output_schema_ref": "schema-v1",
            "started_at": TIME,
            "finished_at": TIME,
        },
        "decision": {"outcome": "DEFER", "reason": "required facts unavailable", "proposal_ref": None},
        "side_effects": [],
    }


def _delivery() -> dict[str, Any]:
    return {
        "contract_version": "architecture-restoration-v1",
        "record_type": "DELIVERY_STATUS",
        "outbox_id": "outbox-test",
        "channel": "grok",
        "state": "RECORDED",
        "recorded_at": TIME,
        "status_evidence_ref": "outbox-row-test",
    }


def test_schema_is_valid_and_accepts_frozen_record_shapes() -> None:
    Draft202012Validator.check_schema(SCHEMA)
    binding = {
        "contract_version": "architecture-restoration-v1",
        "record_type": "PRODUCER_BINDING",
        "account_id": "simulation_account_test",
        "decision_scope": "AG:strategy-v1",
        "producer_id": "main-shadow",
        "config_version": "v1",
        "generation": 1,
        "fence": 1,
        "state": "SHADOW",
        "recorded_at": TIME,
    }
    for record in (_shadow(), _delivery(), binding):
        assert VALIDATOR.is_valid(record), list(VALIDATOR.iter_errors(record))


def test_shadow_requires_provenance_aware_time_and_zero_side_effects() -> None:
    for path, replacement in (
        (("context_refs",), []),
        (("context_refs", 0, "content_sha256"), "unknown"),
        (("trigger", "occurred_at"), "2026-10-13T02:00:00"),
        (("run", "main_trace_ref"), ""),
        (("side_effects",), ["order.submit"]),
    ):
        record = copy.deepcopy(_shadow())
        parent: Any = record
        for key in path[:-1]:
            parent = parent[key]
        parent[path[-1]] = replacement
        assert not VALIDATOR.is_valid(record), path


def test_delivery_claims_require_corresponding_receipts() -> None:
    record = _delivery()
    for state in ("RECORDED", "ATTEMPTED", "SENT"):
        record["state"] = state
        assert VALIDATOR.is_valid(record)
    for state in ("PROVIDER_ACK", "USER_READ"):
        record["state"] = state
        assert not VALIDATOR.is_valid(record)
    record["provider_ack_ref"] = "provider-message-test"
    record["state"] = "PROVIDER_ACK"
    assert VALIDATOR.is_valid(record)
    record["state"] = "USER_READ"
    assert not VALIDATOR.is_valid(record)
    record["user_read_ref"] = "read-receipt-test"
    assert VALIDATOR.is_valid(record)


def test_shadow_trade_retains_proposal_reference_without_authorizing_order() -> None:
    record = _shadow()
    record["decision"]["outcome"] = "TRADE"
    assert not VALIDATOR.is_valid(record)
    record["decision"]["proposal_ref"] = "shadow-plan-test"
    assert VALIDATOR.is_valid(record)
    record["side_effects"] = ["order.submit"]
    assert not VALIDATOR.is_valid(record)
