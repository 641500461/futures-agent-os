"""Synthetic provider replies verify ordering only, never trading opportunity."""

from dataclasses import replace, asdict
import json
from pathlib import Path

import pytest

from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph
from futures_agent_os.agent_orchestration import arch_experts as experts
from futures_agent_os.agent_orchestration import arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, canonical, digest, invoke, prompt

RUNNER_FIELDS = ("runner_binary_sha256", "runner_executable_path", "runner_executable_sha256", "runner_version")


def phase_graph(tmp_path, transport):
    owner, snapshot, now, binding = graph(tmp_path, transport)
    registry = json.loads(owner.registry.path.read_text())
    entry = registry["profiles"]["strategy"]
    profile = replace(ExpertProfile(**entry["config"]), revision=7)
    receipt = invoke(profile, entry["qualification"]["input"], Transport())
    assert receipt["status"] == "COMPLETED"
    registry["profiles"]["strategy"] = {"config": asdict(profile), "qualification": receipt}
    registry["activation"]["profiles_sha256"] = digest(
        {key: item["qualification"]["profile_sha256"] for key, item in registry["profiles"].items()}
    )
    owner.registry.path.write_text(canonical(registry))
    return owner, snapshot, now


def test_revision7_explicitly_orders_proposal_before_independent_reviews():
    text = prompt("strategy", 7)
    assert "generates a proposal BEFORE independent reviews" in text
    assert "upstream={} or reviews not yet run are not, by themselves" in text
    assert "never invent PASS, specialist support or review references" in text
    assert "DATA_SUFFICIENT never requires CANDIDATE" in text
    assert "Critic, Portfolio and Risk still gate candidate readiness" in text
    assert "owner JIT authorization" in text
    assert "arch008-strategy-proposal-stage/1" not in prompt("strategy", 6)


def _check_frozen_before_profiles(monkeypatch):
    frozen = json.loads((Path(__file__).parents[1] / "fixtures/arch008-phase-before-14-profiles.json").read_text())
    checked = 0
    for kind, module, profile_type in [
        ("expert", experts, experts.ExpertProfile),
        ("full_phase", full, full.FullPhaseProfile),
    ]:
        for role, entry in frozen[kind].items():
            old = entry["profile"]
            monkeypatch.setattr(module, "runner_identity", lambda binary, old=old: {k: old[k] for k in RUNNER_FIELDS})
            actual = profile_type(**old["config"]).payload()
            assert actual == old
            assert digest(actual) == entry["profile_sha256"]
            if kind == "expert":
                if role != "strategy":
                    assert prompt(role, 7) == prompt(role, 6)
                else:
                    assert old["config"]["revision"] == 6
                    new = replace(profile_type(**old["config"]), revision=7).payload()
                    expected = {
                        **old,
                        "config": {**old["config"], "revision": 7},
                        "prompt_sha256": digest(prompt("strategy", 7)),
                    }
                    assert new == expected
                    assert new["prompt_sha256"] != old["prompt_sha256"]
            checked += 1
    assert checked == 14


@pytest.mark.usefixtures("frozen_provider_home")
def test_frozen_r6_and_other_thirteen_contract_payloads_remain_compatible(monkeypatch):
    _check_frozen_before_profiles(monkeypatch)


@pytest.mark.usefixtures("frozen_provider_home")
def test_compatibility_does_not_read_already_installed_r7_state(tmp_path, monkeypatch):
    installed = tmp_path / ".runtime/maint004/experts.json"
    installed.parent.mkdir(parents=True)
    installed.write_text(json.dumps({"profiles": {"strategy": {"config": {"revision": 7}}}}))
    original = Path.read_text

    def guarded_read(path, *args, **kwargs):
        if ".runtime/maint004" in str(path):
            pytest.fail("FROZEN_COMPATIBILITY_MUST_NOT_READ_CURRENT_INSTALLED_REGISTRY")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read)
    _check_frozen_before_profiles(monkeypatch)


def test_supported_strategy_with_empty_upstream_proposes_before_required_reviews(tmp_path):
    transport = Transport()
    owner, snapshot, now = phase_graph(tmp_path, transport)
    result = owner.run(snapshot, now, MemoryJournal(), "proposal-before-review")
    assert result["candidate_ready"]
    assert transport.inputs["strategy"]["upstream"] == {}
    assert (
        transport.calls.index("strategy")
        < transport.calls.index("pre_trade_critic")
        < transport.calls.index("portfolio")
        < transport.calls.index("risk_analyst")
    )
    assert result["traces"]["strategy"]["profile"]["config"]["revision"] == 7
    for role in ("pre_trade_critic", "portfolio", "risk_analyst"):
        assert result["traces"][role]["status"] == "COMPLETED"
        assert transport.inputs[role]["upstream"]
    # Research candidate readiness is still not an executable full plan/order.
    assert result["execution_authority"] is False
    assert "full_trade_intent" not in result


@pytest.mark.parametrize(
    "role,change",
    [
        ("pre_trade_critic", {"critic_verdict": "REJECT"}),
        ("portfolio", {"decision": "DEFER"}),
        ("risk_analyst", {"decision": "DEFER"}),
    ],
)
def test_downstream_required_review_rejection_or_defer_still_blocks(tmp_path, role, change):
    transport = Transport(change={role: change})
    owner, snapshot, now = phase_graph(tmp_path, transport)
    result = owner.run(snapshot, now, MemoryJournal(), "review-still-required")
    assert not result["candidate_ready"]
    assert result["decision"] == "DEFER"
    assert role in transport.calls
    assert result["traces"]["strategy"]["output"]["decision"] == "CANDIDATE"


@pytest.mark.parametrize("decision", ["NO_TRADE", "DEFER"])
def test_no_direction_or_cost_aware_protection_can_legitimately_defer(tmp_path, decision):
    reason = "Mixed quote movement does not support a directional trigger or cost-aware protected exit."
    transport = Transport(
        change={
            "strategy": {
                "decision": decision,
                "summary": reason,
                "unknowns": ["A defensible directional trigger and cost-aware invalidation/exit."],
            }
        }
    )
    owner, snapshot, now = phase_graph(tmp_path, transport)
    result = owner.run(snapshot, now, MemoryJournal(), "no-edge-is-valid")
    assert not result["candidate_ready"]
    assert result["traces"]["strategy"]["output"]["summary"] == reason
    assert result["strategy_data_assessment"]["status"] == "DATA_SUFFICIENT"
    assert "main_synthesize" in transport.calls
    assert all(role not in transport.calls for role in ("pre_trade_critic", "portfolio", "risk_analyst"))


def test_new_revision_cannot_reuse_r6_qualification_or_activation_hash(tmp_path):
    owner, snapshot, now, _ = graph(tmp_path, Transport())
    registry = json.loads(owner.registry.path.read_text())
    registry["profiles"]["strategy"]["config"]["revision"] = 7
    owner.registry.path.write_text(canonical(registry))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve("strategy", snapshot, now)


def test_candidate_missing_protection_cannot_be_saved_by_stage_clarification(tmp_path):
    transport = Transport(
        change={
            "strategy": {
                "strategy_intent": {
                    "thesis": "trend",
                    "invalidation": "break",
                    "target_risk": "small",
                    "exit_intent": "exit",
                    "stop_condition": "",
                    "max_loss": "10",
                }
            }
        }
    )
    owner, snapshot, now = phase_graph(tmp_path, transport)
    result = owner.run(snapshot, now, MemoryJournal(), "protection-still-required")
    assert not result["candidate_ready"]
    assert result["traces"]["strategy"]["status"] == "DEFERRED"
    assert result["traces"]["strategy"]["failure_code"] == "ValueError"
    assert all(role not in transport.calls for role in ("pre_trade_critic", "portfolio", "risk_analyst"))


def test_all_54_prior_role_revision_prompt_bytes_are_frozen():
    path = Path(__file__).parents[1] / "fixtures/arch008-expert-prompts-r1-r6-before-phase.json"
    frozen = json.loads(path.read_text())
    assert len(frozen) == 54
    for key, expected in frozen.items():
        role, revision = key.split(":")
        assert digest(prompt(role, int(revision))) == expected


def test_new_valid_qualification_still_requires_new_activation_identity(tmp_path):
    owner, snapshot, now, _ = graph(tmp_path, Transport())
    registry = json.loads(owner.registry.path.read_text())
    entry = registry["profiles"]["strategy"]
    new = replace(ExpertProfile(**entry["config"]), revision=7)
    receipt = invoke(new, entry["qualification"]["input"], Transport())
    assert receipt["status"] == "COMPLETED" and receipt["profile_sha256"] == digest(new.payload())
    registry["profiles"]["strategy"] = {"config": asdict(new), "qualification": receipt}
    # Deliberately retain the previous activation profiles hash.
    owner.registry.path.write_text(canonical(registry))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve("strategy", snapshot, now)
