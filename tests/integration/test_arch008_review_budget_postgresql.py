"""Opted review budget carries a canonical source deadline into full-plan reviews."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import os

import pytest

from futures_agent_os.agent_orchestration import arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_experts import RESERVED_REVIEW_BUDGET
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.full_plan_reviews import verify_stored_plan_reviews
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.shared_kernel import RecordedAt
from test_arch_007_full_phase_postgresql import setup

URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("arch007" not in URL, reason="requires dedicated arch007 disposable database")


def opted(coord):
    coord.execution_policy = {"review_budget_mode": RESERVED_REVIEW_BUDGET}


def test_canonical_source_cap_is_reviewed_and_recovery_is_identical(tmp_path):
    engine, coord, transport, args = setup(tmp_path)
    opted(coord)
    source_expiry = datetime.fromisoformat(args["snapshot"]["snapshot_at"]) + timedelta(minutes=5)
    transport.intent["plan"]["expires_at"] = (source_expiry + timedelta(minutes=5)).isoformat()
    original = deepcopy(transport.intent)
    contexts = []

    def capture(request):
        contexts.append(json.loads(request["input"]))
        return transport(request)

    coord.transport = capture
    result = coord.run(**args)
    assert result["decision"] == "FULL_PLAN", result
    intent = FullTradeIntent.hydrate(result["intent"])
    assert intent.plan.expires_at.value == source_expiry
    assert intent.critic_plan_hash == intent.plan.plan_hash
    assert transport.intent == original  # No mutation of the archived model proposal.
    for context in contexts:
        assert context["source_expires_at"] == source_expiry.isoformat()
        if "economic_intent" in context:
            assert datetime.fromisoformat(context["economic_intent"]["plan"]["expires_at"]) == source_expiry
            assert context["plan_sha256"] == intent.plan.plan_hash
            assert context["subject_sha256"] == intent.review_subject
    with engine.connect() as con:
        assert verify_stored_plan_reviews(con, intent, RecordedAt.from_datetime(datetime.now(UTC)))
    count = len(transport.calls)
    replay = coord.run(**{**args, "now": args["now"] + timedelta(seconds=10)})
    assert replay == result and len(transport.calls) == count == 5
    expired = coord.run(**{**args, "now": source_expiry})
    assert expired["decision"] == "DEFER" and expired["reason"] == "RESEARCH_SOURCE_EXPIRED"
    assert len(transport.calls) == count
    engine.dispose()


def test_default_retains_model_plan_expiry_and_no_new_input(tmp_path):
    engine, coord, transport, args = setup(tmp_path)
    expires = (args["now"] + timedelta(minutes=10)).isoformat()
    transport.intent["plan"]["expires_at"] = expires
    contexts = []

    def capture(request):
        contexts.append(json.loads(request["input"]))
        return transport(request)

    coord.transport = capture
    result = coord.run(**args)
    assert result["decision"] == "FULL_PLAN", result
    assert datetime.fromisoformat(result["intent"]["plan"]["expires_at"]) == datetime.fromisoformat(expires)
    assert all("source_expires_at" not in context for context in contexts)
    assert coord.run(**args) == result and len(transport.calls) == 5
    engine.dispose()


def test_source_phase_deadline_bounds_journal_and_provider(tmp_path, monkeypatch):
    engine, coord, transport, args = setup(tmp_path)
    opted(coord)
    phase_end = args["now"] + timedelta(seconds=20)
    args["snapshot"]["phase_end"] = phase_end.isoformat()
    args["candidate"]["snapshot_sha256"] = digest(args["snapshot"])
    transport.intent["plan"]["evidence_refs"] = [digest(args["snapshot"])]
    transport.intent["plan"]["snapshot_ref"] = "sha256:" + digest(args["snapshot"])
    deadlines = []
    timeouts = []
    original = full.PostgresExpertJournal

    def journal(engine, command, deadline):
        deadlines.append(deadline)
        return original(engine, command, deadline)

    monkeypatch.setattr(full, "PostgresExpertJournal", journal)

    def capture(request):
        timeouts.append(request["timeout_seconds"])
        return transport(request)

    coord.transport = capture
    result = coord.run(**args)
    assert result["decision"] == "FULL_PLAN", result
    assert FullTradeIntent.hydrate(result["intent"]).plan.expires_at.value == phase_end
    assert deadlines == [phase_end]
    assert all(0 < timeout <= 18 for timeout in timeouts)
    closed = coord.run(**{**args, "now": phase_end})
    assert closed["reason"] == "RESEARCH_SOURCE_PHASE_CLOSED"
    engine.dispose()


def test_expired_source_refuses_before_provider_or_new_reviews(tmp_path):
    engine, coord, transport, args = setup(tmp_path)
    opted(coord)
    args["now"] = datetime.fromisoformat(args["snapshot"]["snapshot_at"]) + timedelta(minutes=5)
    result = coord.run(**args)
    assert result["decision"] == "DEFER" and result["reason"] == "RESEARCH_SOURCE_EXPIRED"
    assert not transport.calls
    engine.dispose()


def test_final_revalidation_cannot_return_intent_after_source_expiry(tmp_path, monkeypatch):
    engine, coord, transport, args = setup(tmp_path)
    opted(coord)
    source_expiry = args["now"] + timedelta(minutes=5)
    current = [args["now"]]
    original = coord.registry.resolve

    def resolve(role, **kwargs):
        value = original(role, **kwargs)
        if len(transport.calls) == 5:
            current[0] = source_expiry
        return value

    coord.registry.resolve = resolve

    class InjectedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return current[0].astimezone(tz) if tz else current[0].replace(tzinfo=None)

    monkeypatch.setattr(full, "datetime", InjectedDatetime)
    result = coord.run(**args)
    assert len(transport.calls) == 5
    assert result["decision"] == "DEFER" and result["intent"] is None
    assert result["reason"] == "RESEARCH_SOURCE_DEADLINE"
    engine.dispose()
