"""The published operator schema rejects malformed envelopes and proposals."""

from __future__ import annotations

import json
from pathlib import Path

from jsonschema import Draft202012Validator


SCHEMA = json.loads(
    (Path(__file__).resolve().parents[2] / "schemas" / "grok-operator-v1.json").read_text(encoding="utf-8")
)


def _validator(definition: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/$defs/{definition}", "$defs": SCHEMA["$defs"]})


def test_operator_schema_has_active_root_and_rejects_unversioned_responses():
    Draft202012Validator.check_schema(SCHEMA)
    validator = Draft202012Validator(SCHEMA)
    accepted = {
        "protocol_version": "grok-operator-v1",
        "request_id": "probe-1",
        "status": "OK",
        "result": {"execution_authority": False},
        "error_code": None,
    }
    validator.validate(accepted)
    assert not validator.is_valid(42)
    assert not validator.is_valid({"execution_authority": True})
    assert not validator.is_valid(dict(accepted, protocol_version="unknown"))
    assert not validator.is_valid(dict(accepted, status="TRADE"))


def test_market_history_contract_names_quote_proxy_and_excludes_trade_facts():
    validator = _validator("marketHistoryResult")
    result = {
        "instrument": "SHFE.AG2612",
        "trading_date": "2026-10-09",
        "window": {"start_exclusive": "2026-10-08T13:00:00+00:00", "as_of_inclusive": "2026-10-08T13:05:00+00:00"},
        "source": "consumed_q4_bid_ask_marks",
        "aggregation": "sampled_quote_midpoint_ohlc_proxy",
        "is_trade_bar": False,
        "has_volume_or_open_interest": False,
        "sample_count": 1,
        "first_as_of": "2026-10-08T13:01:00+00:00",
        "last_as_of": "2026-10-08T13:01:00+00:00",
        "coverage": {
            "five_minute_buckets": 1,
            "observed_buckets": 1,
            "empty_buckets": 0,
            "empty_bucket_starts": [],
            "max_sample_gap_seconds": None,
            "last_sample_age_seconds_at_cutoff": 240,
            "last_sample_over_30_seconds_old": True,
        },
        "five_minute_midpoint_proxy": [
            {
                "start_at": "2026-10-08T13:00:00+00:00",
                "sample_count": 1,
                "partial_window": False,
                "first_as_of": "2026-10-08T13:01:00+00:00",
                "last_as_of": "2026-10-08T13:01:00+00:00",
                "midpoint_open": "101",
                "midpoint_high": "101",
                "midpoint_low": "101",
                "midpoint_close": "101",
            }
        ],
        "records": [
            {
                "snapshot_id": "market_snapshot_00000000-0000-7000-8000-000000000000",
                "as_of": "2026-10-08T13:01:00+00:00",
                "bid_price": "100",
                "ask_price": "102",
                "midpoint": "101",
            }
        ],
        "records_truncated": False,
        "execution_authority": False,
    }
    validator.validate(result)
    assert not validator.is_valid(dict(result, aggregation="trade_ohlcv"))
    assert not validator.is_valid(dict(result, execution_authority=True))
    assert not validator.is_valid(dict(result, volume="100"))
    assert not validator.is_valid(
        dict(result, five_minute_midpoint_proxy=[dict(result["five_minute_midpoint_proxy"][0], volume="100")])
    )


def test_proposal_schema_rejects_extra_authority_and_noncanonical_decimals():
    validator = _validator("proposalSubmit")
    proposal = {
        "snapshot_id": "market_snapshot_00000000-0000-7000-8000-000000000000",
        "snapshot_sha256": "a" * 64,
        "action": "OPEN",
        "direction": "LONG",
        "strategy_version": "grok-bot-discretionary-v1",
        "thesis": "fresh quote imbalance",
        "invalidation": "imbalance disappears",
        "target_risk": "100",
        "exit_intent": "exit on invalidation",
        "stop_condition": "owner protection",
        "max_loss": "100",
        "target_exposure": "1",
    }
    validator.validate(proposal)
    assert not validator.is_valid({key: value for key, value in proposal.items() if key != "direction"})
    assert not validator.is_valid(dict(proposal, direction="SIDEWAYS"))
    assert not validator.is_valid(dict(proposal, strategy_version="unreviewed-v2"))
    validator.validate(dict(proposal, research_baseline_ref="strategy-version://" + "b" * 64))
    assert not validator.is_valid(dict(proposal, research_baseline_ref="arbitrary"))
    assert not validator.is_valid(dict(proposal, research_baseline_ref=None))
    assert not validator.is_valid(dict(proposal, execution_authority=True))
    assert not validator.is_valid(dict(proposal, target_risk="1E2"))
    assert not validator.is_valid(dict(proposal, max_loss="+1"))
    assert not validator.is_valid(dict(proposal, target_exposure=1))
    validator.validate(
        {
            "snapshot_id": proposal["snapshot_id"],
            "snapshot_sha256": proposal["snapshot_sha256"],
            "action": "NO_TRADE",
            "reason": "No defensible edge",
        }
    )


def test_bot_work_claim_and_outcome_shapes_are_closed():
    claim = _validator("workClaim")
    claim.validate({})
    claim.validate({"kind": "TRADE_REVIEW"})
    assert not claim.is_valid({"kind": "REAL_ORDER"})
    assert not claim.is_valid({"lease_until": "forever"})
    outcome = _validator("workOutcome")
    valid = {
        "work_id": "agent_work_task_00000000-0000-7000-8000-000000000000",
        "claim_request_id": "claim-1",
        "outcome": {"decision": "NO_TRADE"},
    }
    outcome.validate(valid)
    assert not outcome.is_valid(dict(valid, outcome={}))
    assert not outcome.is_valid(dict(valid, claim_request_id=" "))
    review = _validator("reviewSubmit")
    valid_review = {
        "episode_id": "trade_episode_00000000-0000-7000-8000-000000000000",
        "fill_id": "fill_00000000-0000-7000-8000-000000000000",
        "judgment": {
            "process_quality": "UNKNOWN",
            "outcome_quality": "UNKNOWN",
            "execution_quality": "UNKNOWN",
            "market_path_quality": "UNKNOWN",
            "findings": ["Observed exit"],
            "cause_hypotheses": [],
            "observation": "Cause unknown",
        },
        "claim_request_id": "claim-1",
    }
    review.validate(valid_review)
    assert not review.is_valid(dict(valid_review, claim_request_id=" "))
    assert not review.is_valid({"fill_id": valid_review["fill_id"], "judgment": {"summary": "observed exit"}})
