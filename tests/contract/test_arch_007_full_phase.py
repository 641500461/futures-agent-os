"""Complete-phase profiles and typed proposal boundary, with labelled fixtures."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from futures_agent_os.agent_orchestration.arch_full_phase import (
    FullPhaseCoordinator,
    FullPhaseProfile,
    ROLES,
    invoke,
)
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.shared_kernel import EntityId


def output(context, *, decision="DEFER", intent=None):
    return {
        "decision": decision,
        "reason": "fixture research assessment",
        "intent": intent,
        "subject_sha256": context.get("subject_sha256", ""),
        "evidence_refs": context["allowed_refs"],
        "verdict": "PASS" if decision == "FULL_PLAN" else "DEFER",
        "severity": "LOW",
        "unresolved": [] if decision == "FULL_PLAN" else ["missing qualified facts"],
    }


class Transport:
    def __init__(self, intent=None, mutation=None):
        self.calls = []
        self.intent = intent
        self.mutation = mutation

    def __call__(self, request):
        role = request["instructions"].split("role=")[1].split(".")[0]
        context = json.loads(request["input"])
        self.calls.append(role)
        value = output(context)
        if self.intent is not None:
            value = output(context, decision="FULL_PLAN", intent=self.intent if role == "strategy_plan" else None)
        if self.mutation == "subject" and role == "main_plan":
            value["subject_sha256"] = "b" * 64
        if self.mutation == "review" and role == "portfolio":
            value.update(decision="DEFER", verdict="REVISE", unresolved=["concentration"])
        response = {
            "status": "completed",
            "timed_out": False,
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "model_provider": "openai",
            "provider_response_observed": True,
            "reroutes": [],
            "dynamic_calls": [],
            "server_requests": [],
            "item_types": ["agentMessage"],
            "final_texts": [json.dumps(value)],
            "usage": {"inputTokens": 10, "outputTokens": 1, "totalTokens": 11},
            "response_id": "fixture-only",
        }
        if self.mutation == "model":
            response["model"] = "other"
        if self.mutation == "tools":
            response["server_requests"] = ["shell"]
        if self.mutation == "usage":
            response["usage"]["totalTokens"] = None
        return response


def registry(tmp_path, now, account="simulation_account_00000000-0000-7000-8000-000000000001"):
    context = {"snapshot": {"purpose": "RESEARCH"}, "allowed_refs": ["a" * 64], "subject_sha256": ""}
    profiles = {}
    for role in ROLES:
        p = FullPhaseProfile(role, "/bin/echo")
        trace = invoke(p, context, Transport())
        assert trace["status"] == "COMPLETED"
        profiles[role] = {"config": trace["profile"]["config"], "qualification": trace}
    root = {
        "profiles": profiles,
        "activation": {
            "mode": "SIMULATION_PROPOSAL_ONLY",
            "account_id": account,
            "decision_scope": "ag-shadow",
            "strategy_ref": "strategy:ag",
            "active_from": (now - timedelta(minutes=1)).isoformat(),
            "active_until": (now + timedelta(minutes=10)).isoformat(),
            "profiles_sha256": digest({r: e["qualification"]["profile_sha256"] for r, e in profiles.items()}),
        },
    }
    path = tmp_path / "full-registry.json"
    path.write_text(json.dumps(root))
    return path


@pytest.mark.parametrize("mutation", ["model", "tools", "usage", "subject"])
def test_exact_receipt_and_full_subject_fail_closed(mutation):
    role = "main_plan" if mutation == "subject" else "strategy_plan"
    trace = invoke(
        FullPhaseProfile(role, "/bin/echo"),
        {"allowed_refs": ["a" * 64], "subject_sha256": "a" * 64},
        Transport(mutation=mutation),
    )
    assert trace["status"] == "DEFERRED"


def test_activation_is_separate_and_exact_scope(tmp_path):
    now = datetime.now(UTC)
    path = registry(tmp_path, now)
    coord = FullPhaseCoordinator(None, path, Transport())
    assert coord.ready(
        account_id="simulation_account_00000000-0000-7000-8000-000000000001",
        decision_scope="ag-shadow",
        strategy_ref="strategy:ag",
        now=now,
    )
    assert not coord.ready(account_id="different", decision_scope="ag-shadow", strategy_ref="strategy:ag", now=now)
    root = json.loads(path.read_text())
    root["profiles"]["risk"]["qualification"]["provider_receipt"]["model"] = "other"
    path.write_text(json.dumps(root))
    assert not coord.ready(
        account_id="simulation_account_00000000-0000-7000-8000-000000000001",
        decision_scope="ag-shadow",
        strategy_ref="strategy:ag",
        now=now,
    )


def test_candidate_boolean_cannot_replace_missing_artifacts(tmp_path):
    now = datetime.now(UTC)
    account = EntityId.new("simulation_account")
    path = registry(tmp_path, now, str(account))
    transport = Transport()
    coord = FullPhaseCoordinator(None, path, transport)
    snapshot = {"instrument": "SHFE.ag2612"}
    result = coord.run(
        run_id=account.value,
        snapshot=snapshot,
        candidate={
            "candidate_ready": True,
            "snapshot_sha256": digest(snapshot),
            "research_binding": {
                "hypothesis_ref": "h",
                "strategy_ref": "strategy:ag",
                "strategy_version": "v1",
                "scope": {"instrument": "SHFE.ag2612", "decision_scope": "ag-shadow"},
                "horizon": "intraday",
            },
        },
        account_id=account,
        strategy_ref="strategy:ag",
        decision_scope="ag-shadow",
        now=now,
    )
    assert result["decision"] == "DEFER" and result["reason"] == "REQUIRED_CANDIDATE_ARTIFACT_MISSING"
    assert transport.calls == []
