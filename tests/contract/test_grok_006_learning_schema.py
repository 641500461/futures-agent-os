"""Typed P5 operator payloads keep learning output below owner authority."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from jsonschema import Draft202012Validator

from futures_agent_os.adapters.grok_operator import _public_episode
from futures_agent_os.cli import build_parser

SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas" / "grok-operator-v1.json").read_text(encoding="utf-8")
)


def _validator(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


def test_episode_review_accepts_unknown_cause_and_rejects_authority_fields():
    review = _validator("reviewSubmit")
    payload = {
        "episode_id": "trade_episode_00000000-0000-7000-8000-000000000000",
        "fill_id": "fill_00000000-0000-7000-8000-000000000000",
        "judgment": {
            "process_quality": "UNKNOWN",
            "outcome_quality": "UNKNOWN",
            "execution_quality": "UNKNOWN",
            "market_path_quality": "UNKNOWN",
            "findings": ["Evidence is incomplete"],
            "cause_hypotheses": [],
            "observation": "Cause remains unknown",
            "lesson_candidate": {
                "statement": "Test another sample",
                "evidence_requirements": ["Out of sample data"],
                "scope": ["SHFE.ag2610"],
                "confidence": "0.2",
                "expiry_policy": "30 days",
                "validation_plan": "Run a declared replay",
            },
        },
    }
    review.validate(payload)
    assert not review.is_valid(dict(payload, execution_authority=True))
    bad = json.loads(json.dumps(payload))
    bad["judgment"]["lesson_candidate"]["confidence"] = "1.2"
    assert not review.is_valid(bad)
    bad = json.loads(json.dumps(payload))
    bad["judgment"]["findings"] = []
    assert not review.is_valid(bad)


def test_feedback_shape_requires_source_and_excludes_market_facts():
    feedback = _validator("feedbackSubmit")
    value = {"source_ref": "local-user-note:1", "feedback": {"kind": "CORRECTION", "text": "Try a wider filter"}}
    feedback.validate(value)
    assert not feedback.is_valid(dict(value, source_ref=""))
    assert not feedback.is_valid(dict(value, market_fact=True))
    assert not feedback.is_valid(dict(value, feedback={"kind": "LAW", "text": "always true"}))


def test_public_review_fact_packet_is_bounded_and_sourced():
    fact = {
        "source_kind": "SYSTEM",
        "source_context": "ACCOUNTING",
        "event_type": "ACCOUNTING",
        "source_ref": "ledger:example",
        "occurred_at": datetime(2026, 9, 23, tzinfo=UTC),
        "payload_sha256": "a" * 64,
        "payload": {"entry_type": "FEE", "amount": "-1"},
    }
    public = _public_episode({"ready": True, "source_refs": ["accounting:example"] * 129, "source_facts": [fact] * 129})
    assert len(public["source_refs"]) == 128
    assert len(public["review_facts"]) == 128
    assert public["review_facts_total"] == 129
    assert public["review_facts_truncated"] is True
    assert public["review_facts"][0]["source_ref"] == "ledger:example"
    assert "source_facts" not in public


def test_validation_and_upgrade_suggestion_shapes_are_proposal_only():
    validate = _validator("lessonValidate")
    candidate_id = "lesson_candidate_00000000-0000-7000-8000-000000000000"
    validation_id = "lesson_validation_00000000-0000-7000-8000-000000000000"
    validate.validate({"candidate_id": candidate_id, "experiment_sha256": "a" * 64})
    assert not validate.is_valid({"candidate_id": candidate_id, "experiment_sha256": "bad"})
    propose = _validator("upgradePropose")
    payload = {
        "candidate_id": candidate_id,
        "validation_id": validation_id,
        "recommendation": "PROPOSE_VERSION",
        "baseline_strategy_ref": f"strategy-version://{'b' * 64}",
        "config_changes": {"entry_threshold": "0.2"},
        "rationale": "Test a declared filter",
    }
    propose.validate(payload)
    assert not propose.is_valid(dict(payload, activation_allowed=True))
    assert not propose.is_valid(dict(payload, config_changes={"python_code": "print('trade')"}))
    assert not propose.is_valid(dict(payload, config_changes={}))
    assert not propose.is_valid(dict(payload, recommendation="RESEARCH_MORE"))
    parser = build_parser()
    assert (
        parser.parse_args(["operator", "lessons", "validate", "--request-id", "v1", "--input", "v.json"]).lessons_action
        == "validate"
    )
    assert (
        parser.parse_args(
            ["operator", "lessons", "propose-upgrade", "--request-id", "p1", "--input", "p.json"]
        ).lessons_action
        == "propose-upgrade"
    )
