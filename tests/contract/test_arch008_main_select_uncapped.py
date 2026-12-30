"""Isolated synthetic opt-in; no provider, production database or state writes."""

from dataclasses import replace
from datetime import UTC, datetime
import json

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert
from futures_agent_os.agent_orchestration import arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy
from test_arch_003_experts import MemoryJournal, Transport, coordinator, snapshot


def profile(role="main_select", cap=None):
    return expert.ExpertProfile(role, "test", 6, "gpt-6.1-sol", "low", "/bin/echo", max_tokens=cap, timeout_seconds=60)


def context():
    return {"snapshot": snapshot(datetime.now(UTC)), "allowed_refs": ["fixture"]}


@pytest.mark.parametrize("total", [32000, 32001, 50001, 750000, 10**20])
def test_explicit_null_has_no_numerical_local_total_cap(total):
    base = Transport(candidate=False, roles=[])
    requests = []

    def transport(request):
        requests.append(request)
        return {**base(request), "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}}

    trace = expert.invoke(profile(), context(), transport)
    assert trace["status"] == "COMPLETED", trace
    assert trace["budget"] == {"tokens": None, "wall_seconds": 60, "tools": 0}
    assert trace["token_budget_warnings"][0]["max_total_tokens"] is None
    assert trace["provider_receipt"]["usage"]["totalTokens"] == total
    request = requests[0]
    assert request["tools"] == () and request["effort"] == "low"
    assert request["timeout_seconds"] == 60
    assert request["model_budget_policy"]["max_total_tokens"] is None
    assert request["model_budget_policy"]["graph_aggregate_token_cap"] is None
    bounded = profile(cap=32000).payload()
    assert request["instructions"] == expert.prompt("main_select", 6)
    assert request["output_schema"] == expert.schema("main_select")
    assert trace["profile"]["provider_environment"] == bounded["provider_environment"]


@pytest.mark.parametrize("role", sorted(set(expert.MISSIONS) - {"main_select"}))
def test_null_opt_in_is_exact_selector_only(role):
    with pytest.raises(ValueError):
        profile(role).payload()
    with pytest.raises(ValueError):
        model_budget_policy(role, None)


@pytest.mark.parametrize("role", full.ROLES)
def test_full_phase_profiles_stay_bounded(role):
    with pytest.raises(ValueError):
        full.FullPhaseProfile(role, "/bin/echo", max_tokens=None).payload()


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        {"inputTokens": 33000, "outputTokens": 1},
        {"inputTokens": 33000, "outputTokens": 1, "totalTokens": 33000},
        {"inputTokens": -1, "outputTokens": 33002, "totalTokens": 33001},
        {"inputTokens": True, "outputTokens": 33000, "totalTokens": 33001},
        {"inputTokens": 33000.0, "outputTokens": 1, "totalTokens": 33001},
        {"inputTokens": 33000, "outputTokens": 1, "totalTokens": 33001, "reasoningOutputTokens": 2},
    ],
)
def test_uncapped_still_requires_exact_complete_usage(usage):
    base = Transport(candidate=False, roles=[])
    trace = expert.invoke(profile(), context(), lambda r: {**base(r), "usage": usage})
    assert trace["status"] == "DEFERRED"
    assert "token_budget_warnings" not in trace


def test_old_numeric_cap_remains_active_and_diagnostic():
    base = Transport(candidate=False, roles=[])
    trace = expert.invoke(
        profile(cap=32000),
        context(),
        lambda r: {
            **base(r),
            "usage": {"inputTokens": 33000, "outputTokens": 1, "totalTokens": 33001},
        },
    )
    assert trace["status"] == "DEFERRED"
    assert trace["token_usage_validation"] == {
        "code": "OBSERVED_TOTAL_EXCEEDS_LOCAL_CAP",
        "local_total_token_cap": 32000,
        "observed_total_tokens": 33001,
    }


def test_old_receipt_cannot_be_relabelled_unlimited(tmp_path):
    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    root["profiles"]["main_select"]["config"]["max_tokens"] = None
    owner.registry.path.write_text(expert.canonical(root))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve("main_select", snapshot(now), now)


@pytest.mark.parametrize("synthesis_cap", [32000, 50000])
def test_real_graph_uses_one_uncapped_selector_bounded_others_and_replays(tmp_path, synthesis_cap):
    now = datetime.now(UTC)

    class LargeSelector(Transport):
        def __call__(self, request):
            result = super().__call__(request)
            role = request["instructions"].split("role=", 1)[1].split(".", 1)[0]
            total = 750000 if role == "main_select" else synthesis_cap if role == "main_synthesize" else 32000
            return {**result, "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}}

    transport = LargeSelector()
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    for role, cap in (("main_select", None), ("main_synthesize", synthesis_cap)):
        entry = root["profiles"][role]
        candidate = replace(expert.ExpertProfile(**entry["config"]), max_tokens=cap)
        receipt = expert.invoke(candidate, entry["qualification"]["input"], transport)
        assert receipt["status"] == "COMPLETED"
        entry.update(config=receipt["profile"]["config"], qualification=receipt)
    root["activation"]["profiles_sha256"] = expert.digest(
        {k: v["qualification"]["profile_sha256"] for k, v in root["profiles"].items()}
    )
    owner.registry.path.write_text(expert.canonical(root))
    owner.transport = transport
    owner.execution_policy = {
        "mode": "ADVISOR_REQUIRED",
        "registered": True,
        "policy_ref": "fixture:policy",
        "version": 1,
        "registered_algorithms": ["MARKET", "LIMIT"],
    }
    journal = MemoryJournal()
    result = owner.run(snapshot(now), now, journal, "selector-unlimited")
    assert result["candidate_ready"] is True, result
    assert result["usage"]["tokens_including_checkpoint_receipts"] == 750000 + 224000 + synthesis_cap
    assert result["usage"]["main_select_tokens_observed"] == 750000
    assert result["usage"]["bounded_calls_tokens_observed"] == 224000 + synthesis_cap
    budget = result["graph_budget"]
    assert budget["max_tokens"] is None
    assert budget["bounded_calls_max_tokens"] == 224000 + synthesis_cap
    assert budget["specialist_max_tokens"] == 224000
    assert budget["uncapped_roles"] == ["main_select"]
    assert budget["per_call_max_tokens_by_role"]["main_select"] is None
    assert budget["max_model_calls"] == 9 and budget["max_wall_seconds"] == 120 and budget["max_tools"] == 0
    assert result["execution_authority"] is False and result["side_effects"] == []
    count = len(transport.calls)
    replay = owner.run(snapshot(now), now, journal, "selector-unlimited")
    assert replay["candidate_ready"] is True
    assert len(transport.calls) == count
    assert replay["usage"]["new_provider_turns"] == 0
    assert replay["usage"]["reused_provider_turns"] == 9


def test_null_profile_keeps_local_transport_deadline_and_no_retry():
    from futures_agent_os.adapters.codex_app_server import LocalProviderDeadlineExceeded

    calls = []

    def timeout(request):
        calls.append(request)
        raise LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")

    trace = expert.invoke(profile(), context(), timeout, timeout_seconds=2)
    assert trace["status"] == "DEFERRED"
    assert trace["deadline_exceeded"] is True
    assert trace["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"
    assert len(calls) == 1 and calls[0]["timeout_seconds"] == 2


@pytest.mark.parametrize(
    "change",
    [
        {"dynamic_calls": [{"tool": "forbidden"}]},
        {"reroutes": [{"model": "other"}]},
        {"server_requests": ["forbidden"]},
        {"model": "other"},
    ],
)
def test_null_profile_keeps_exact_empty_tool_and_provider_policy(change):
    base = Transport(candidate=False, roles=[])
    trace = expert.invoke(profile(), context(), lambda request: {**base(request), **change})
    assert trace["status"] == "DEFERRED"
