"""Current model defaults, legacy replay identities and graph reservations."""

from dataclasses import replace
from datetime import UTC, datetime
import json

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert, arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy
from test_arch_003_experts import MemoryJournal, Transport, coordinator, snapshot
from test_arch_007_full_phase import Transport as FullTransport


@pytest.mark.parametrize("role", sorted(expert.MISSIONS))
@pytest.mark.parametrize("total", [32001, 50000, 50001])
def test_current_expert_defaults_enforce_50000(role, total):
    profile = expert.ExpertProfile(role, role, 1, "gpt-6.1-sol", "low", "/bin/echo")
    base = Transport(candidate=False, roles=[])
    context = {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))}
    trace = expert.invoke(
        profile,
        context,
        lambda request: {
            **base(request),
            "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total},
        },
    )
    assert trace["status"] == ("COMPLETED" if total <= 50000 else "DEFERRED")
    assert trace["budget"]["tokens"] == 50000
    if total <= 50000:
        assert trace["token_budget_warnings"][0]["max_total_tokens"] == 50000


@pytest.mark.parametrize("role", full.ROLES)
@pytest.mark.parametrize("cap,total", [(50000, 50000), (50000, 50001), (32000, 32001)])
def test_full_phase_current_default_and_legacy_caps(role, cap, total):
    profile = full.FullPhaseProfile(role, "/bin/echo", max_tokens=cap)
    base = FullTransport()
    context = {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC)), "subject_sha256": ""}
    trace = full.invoke(
        profile,
        context,
        lambda request: {
            **base(request),
            "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total},
        },
    )
    assert trace["status"] == ("COMPLETED" if total <= cap else "DEFERRED")
    if cap == 32000:
        assert profile.payload()["model_budget_policy"] == model_budget_policy()
    if total <= cap:
        assert trace["token_budget_warnings"][0]["max_total_tokens"] == cap


@pytest.mark.parametrize("selector_cap", [None, 50000])
def test_current_qualified_graph_reserves_all_specialists_and_replays(tmp_path, selector_cap):
    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    for role, entry in root["profiles"].items():
        profile = replace(
            expert.ExpertProfile(**entry["config"]), max_tokens=selector_cap if role == "main_select" else 50000
        )
        receipt = expert.invoke(profile, entry["qualification"]["input"], Transport())
        assert receipt["status"] == "COMPLETED"
        entry.update(config=receipt["profile"]["config"], qualification=receipt)
    root["activation"]["profiles_sha256"] = expert.digest(
        {role: entry["qualification"]["profile_sha256"] for role, entry in root["profiles"].items()}
    )
    owner.registry.path.write_text(expert.canonical(root))

    class AtCap(Transport):
        def __call__(self, request):
            return {
                **super().__call__(request),
                "usage": {"inputTokens": 49900, "outputTokens": 100, "totalTokens": 50000},
            }

    owner.transport = AtCap()
    owner.execution_policy = {
        "mode": "ADVISOR_REQUIRED",
        "registered": True,
        "policy_ref": "fixture:policy",
        "version": 1,
        "registered_algorithms": ["MARKET", "LIMIT"],
    }
    journal = MemoryJournal()
    result = owner.run(snapshot(now), now, journal, "current50")
    assert result["candidate_ready"] is True, result
    budget = result["graph_budget"]
    assert budget["specialist_max_tokens"] == 350000
    assert budget["max_tokens"] == (None if selector_cap is None else 450000)
    if selector_cap is None:
        assert budget["bounded_calls_max_tokens"] == 400000
    assert all(trace["status"] == "COMPLETED" for trace in result["traces"].values())
    replay = owner.run(snapshot(now), now, journal, "current50")
    assert replay["usage"]["new_provider_turns"] == 0
    assert replay["graph_budget"] == budget
