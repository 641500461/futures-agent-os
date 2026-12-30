"""Synthesis-only opt-in budget; no provider or production database calls."""

from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert, arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy
from test_arch_003_experts import Transport, MemoryJournal, coordinator, snapshot


def profile(role="main_synthesize", cap=50000):
    return expert.ExpertProfile(role, "test", 6, "gpt-6.1-sol", "low", "/bin/echo", max_tokens=cap)


@pytest.mark.parametrize("total", [27999, 28000, 32000, 32001, 49999, 50000, 50001])
def test_synthesis_observed_total_cap_and_warning(total):
    base = Transport(candidate=False)
    requests = []

    def transport(request):
        requests.append(request)
        return {**base(request), "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}}

    trace = expert.invoke(profile(), {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))}, transport)
    assert trace["status"] == ("DEFERRED" if total > 50000 else "COMPLETED")
    assert requests[0]["model_budget_policy"]["max_total_tokens"] == 50000
    assert requests[0]["effort"] == "low" and requests[0]["tools"] == ()
    assert trace["budget"]["tokens"] == 50000
    if total <= 50000:
        assert bool(trace["token_budget_warnings"]) == (total >= 28000)
        if total >= 28000:
            assert trace["token_budget_warnings"][0]["max_total_tokens"] == 50000


@pytest.mark.parametrize("role", sorted(set(expert.MISSIONS) - {"main_synthesize", "strategy"}))
def test_other_expert_roles_can_opt_in_with_old_caps_replayable(role):
    assert profile(role).payload()["config"]["max_tokens"] == 50000
    base = Transport(candidate=False)
    trace = expert.invoke(
        profile(role, 32000),
        {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))},
        lambda r: {**base(r), "usage": {"inputTokens": 32000, "outputTokens": 1, "totalTokens": 32001}},
    )
    assert trace["status"] == "DEFERRED"


@pytest.mark.parametrize("role", full.ROLES)
def test_full_phase_caps_default_to_50000(role):
    assert full.FullPhaseProfile(role, "/bin/echo").payload()["config"]["max_tokens"] == 50000


@pytest.mark.parametrize("bad", [50001, True, None, -1, 50000.0])
def test_synthesis_invalid_cap_is_rejected(bad):
    with pytest.raises(ValueError):
        profile(cap=bad).payload()


@pytest.mark.usefixtures("frozen_provider_home")
def test_all_frozen_profile_identities_remain_exact(monkeypatch):
    fixture = json.loads((Path(__file__).parents[1] / "fixtures/arch008-phase-before-14-profiles.json").read_text())
    for kind, module in (("expert", expert), ("full_phase", full)):
        for entry in fixture[kind].values():
            old = entry["profile"]
            runner_keys = set(old) - {
                "config",
                "provider",
                "prompt_binding",
                "prompt_sha256",
                "schema_binding",
                "schema_sha256",
                "toolset_binding",
                "toolset_sha256",
                "provider_environment",
                "model_budget_policy",
            }
            monkeypatch.setattr(
                module, "runner_identity", lambda _, old=old, keys=runner_keys: {k: old[k] for k in keys}
            )
            cls = expert.ExpertProfile if kind == "expert" else full.FullPhaseProfile
            assert cls(**old["config"]).payload() == old
    assert profile(cap=32000).payload()["model_budget_policy"] == model_budget_policy()
    assert expert.digest(profile().payload()) != expert.digest(profile(cap=32000).payload())


def test_old_synthesis_receipt_cannot_be_relabelled_as_new_budget(tmp_path):
    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    root["profiles"]["main_synthesize"]["config"]["max_tokens"] = 50000
    owner.registry.path.write_text(expert.canonical(root))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve("main_synthesize", snapshot(now), now)


@pytest.mark.parametrize("synthesis_cap", [32000, 50000])
def test_larger_synthesis_graph_budget_and_exact_checkpoint_replay(tmp_path, synthesis_cap):
    now = datetime.now(UTC)

    class AtCap(Transport):
        def __call__(self, request):
            result = super().__call__(request)
            total = synthesis_cap if "role=main_synthesize." in request["instructions"] else 32000
            return {**result, "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}}

    transport = AtCap()
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    entry = root["profiles"]["main_synthesize"]
    candidate = replace(expert.ExpertProfile(**entry["config"]), max_tokens=synthesis_cap)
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
    result = owner.run(snapshot(now), now, journal, "synthesis50")
    assert result["candidate_ready"] is True, result
    assert result["usage"]["tokens_including_checkpoint_receipts"] == 256000 + synthesis_cap
    assert result["graph_budget"]["max_tokens"] == 256000 + synthesis_cap
    assert result["graph_budget"]["specialist_max_tokens"] == 224000
    assert result["graph_budget"]["max_model_calls"] == 9
    if synthesis_cap > 32000:
        assert result["graph_budget"]["per_call_max_tokens_by_role"] == {"main_synthesize": synthesis_cap}
    else:
        assert "per_call_max_tokens_by_role" not in result["graph_budget"]
    assert result["execution_authority"] is False and result["side_effects"] == []
    calls = len(transport.calls)
    replay = owner.run(snapshot(now), now, journal, "synthesis50")
    assert replay["candidate_ready"] is True
    assert replay["usage"]["tokens_including_checkpoint_receipts"] == 256000 + synthesis_cap
    assert len(transport.calls) == calls


@pytest.mark.parametrize(
    "usage",
    [
        {"inputTokens": 49900, "outputTokens": 100, "totalTokens": 49999},
        {"inputTokens": -1, "outputTokens": 1, "totalTokens": 0},
        {"inputTokens": True, "outputTokens": 100, "totalTokens": 101},
        {"inputTokens": 49900, "outputTokens": 100, "totalTokens": 50000, "reasoningOutputTokens": 101},
    ],
)
def test_synthesis_new_cap_still_requires_consistent_observed_usage(usage):
    base = Transport(candidate=False)
    trace = expert.invoke(
        profile(),
        {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))},
        lambda request: {**base(request), "usage": usage},
    )
    assert trace["status"] == "DEFERRED"
    assert "token_budget_warnings" not in trace
