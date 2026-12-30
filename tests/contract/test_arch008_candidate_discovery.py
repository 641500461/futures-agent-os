"""Opt-in proposal discovery; synthetic replies prove gates, never profitability."""

from dataclasses import asdict, replace
import json
from pathlib import Path

import pytest

from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, canonical, digest, invoke, prompt


def discovery_graph(tmp_path, transport):
    owner, data, now, _ = graph(tmp_path, transport)
    registry = json.loads(owner.registry.path.read_text())
    for role in ("main_select", "strategy"):
        entry = registry["profiles"][role]
        profile = replace(ExpertProfile(**entry["config"]), revision=8)
        receipt = invoke(profile, entry["qualification"]["input"], Transport())
        assert receipt["status"] == "COMPLETED"
        registry["profiles"][role] = {"config": asdict(profile), "qualification": receipt}
    registry["activation"]["profiles_sha256"] = digest(
        {key: item["qualification"]["profile_sha256"] for key, item in registry["profiles"].items()}
    )
    owner.registry.path.write_text(canonical(registry))
    return owner, data, now


def test_all_63_historical_prompt_hashes_remain_frozen():
    frozen = json.loads(
        (Path(__file__).parents[1] / "fixtures/arch008-expert-prompts-r1-r7-before-discovery.json").read_text()
    )
    assert len(frozen) == 63
    for key, expected in frozen.items():
        role, revision = key.split(":")
        assert digest(prompt(role, int(revision))) == expected
        if role not in {"main_select", "strategy"}:
            assert prompt(role, 8) == prompt(role, 7)


def test_r8_scopes_selection_and_requires_falsifiable_cost_aware_hypotheses():
    selection, strategy = prompt("main_select", 8), prompt("strategy", 8)
    assert "requires all six core specialists" not in selection
    assert "Without a scoped contract the legacy six-core-specialist requirement remains" in selection
    assert "deterministic required_roles" in selection
    assert "Do not demand a finished StrategyCandidate" in selection
    for text in (selection, strategy):
        assert "long and short hypotheses against the SAME supplied" in text
        assert "Do not require proof that a future profit target WILL be reached" in text
        assert "NO_TRADE and DEFER remain valid" in text
        assert "Never relabel an earlier decision" in text
    for requirement in (
        "explicit side, entry trigger and price/band in thesis",
        "structural invalidation and stop condition tied to thesis failure",
        "exit objective and holding deadline",
        "adverse-slippage assumptions distinguished from facts",
        "do not infer a loss budget from risk capacity",
        "canonical owner JIT authorization",
    ):
        assert requirement in strategy
    assert "arch008-candidate-discovery/1" not in prompt("main_select", 7)
    assert "arch008-candidate-discovery/1" not in prompt("strategy", 7)


@pytest.mark.parametrize("role", ["main_select", "strategy"])
def test_r8_cannot_reuse_prior_qualification(tmp_path, role):
    owner, data, now, _ = graph(tmp_path, Transport())
    registry = json.loads(owner.registry.path.read_text())
    registry["profiles"][role]["config"]["revision"] = 8
    owner.registry.path.write_text(canonical(registry))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve(role, data, now)


@pytest.mark.parametrize("role", ["main_select", "strategy"])
def test_r8_new_qualification_still_requires_new_activation(tmp_path, role):
    owner, data, now, _ = graph(tmp_path, Transport())
    registry = json.loads(owner.registry.path.read_text())
    entry = registry["profiles"][role]
    profile = replace(ExpertProfile(**entry["config"]), revision=8)
    receipt = invoke(profile, entry["qualification"]["input"], Transport())
    assert receipt["status"] == "COMPLETED"
    registry["profiles"][role] = {"config": asdict(profile), "qualification": receipt}
    owner.registry.path.write_text(canonical(registry))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve(role, data, now)


def test_r8_candidate_runs_independent_reviews_but_cannot_execute(tmp_path):
    transport = Transport()
    owner, data, now = discovery_graph(tmp_path, transport)
    result = owner.run(data, now, MemoryJournal(), "r8-candidate")
    assert result["candidate_ready"]
    assert transport.inputs["strategy"]["upstream"] == {}
    for role in ("pre_trade_critic", "portfolio", "risk_analyst"):
        assert transport.calls.index("strategy") < transport.calls.index(role)
        assert result["traces"][role]["status"] == "COMPLETED"
    assert result["execution_authority"] is False
    assert result["side_effects"] == []
    assert "full_trade_intent" not in result


@pytest.mark.parametrize("decision", ["NO_TRADE", "DEFER"])
def test_r8_preserves_strategy_abstention(tmp_path, decision):
    transport = Transport(change={"strategy": {"decision": decision, "summary": "Unsupported entry or protection."}})
    owner, data, now = discovery_graph(tmp_path, transport)
    result = owner.run(data, now, MemoryJournal(), "r8-no-edge")
    assert not result["candidate_ready"]
    assert result["traces"]["strategy"]["output"]["decision"] == decision
    assert all(role not in transport.calls for role in ("pre_trade_critic", "portfolio", "risk_analyst"))
    assert result["execution_authority"] is False


@pytest.mark.parametrize(
    "role,change",
    [
        ("pre_trade_critic", {"critic_verdict": "REJECT"}),
        ("portfolio", {"decision": "DEFER"}),
        ("risk_analyst", {"decision": "DEFER"}),
        (
            "strategy",
            {
                "strategy_intent": {
                    "thesis": "x",
                    "invalidation": "x",
                    "target_risk": "x",
                    "exit_intent": "x",
                    "stop_condition": "",
                    "max_loss": "x",
                }
            },
        ),
    ],
)
def test_r8_cannot_override_review_or_protection_blockers(tmp_path, role, change):
    transport = Transport(change={role: change})
    owner, data, now = discovery_graph(tmp_path, transport)
    result = owner.run(data, now, MemoryJournal(), "r8-blocker")
    assert not result["candidate_ready"]
    assert result["execution_authority"] is False
