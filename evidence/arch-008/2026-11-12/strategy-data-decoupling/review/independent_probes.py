from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from test_arch_008_strategy_data_graph import graph
from test_arch_003_experts import Transport, MemoryJournal
from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseCoordinator
from futures_agent_os.shared_kernel import EntityId


def test_missing_contract_policy_cannot_revert_revision6_to_legacy():
    with TemporaryDirectory() as temp:
        owner, data, now, _ = graph(Path(temp), Transport())
        policy = {k: v for k, v in owner.execution_policy.items() if k != "strategy_data_contracts"}
        data["strategy_required_fields"] = []
        data.pop("research_proposals", None)
        r = ExpertShadowCoordinator(owner.registry, Transport(), None, policy).run(
            data, now, MemoryJournal(), "missing"
        )
        assert not r["candidate_ready"]


def test_applicable_regime_failure_blocks():
    with TemporaryDirectory() as temp:
        owner, data, now, _ = graph(
            Path(temp), Transport(change={"market_regime": {"decision": "DEFER"}}), requires_regime=True
        )
        assert not owner.run(data, now, MemoryJournal(), "regime")["candidate_ready"]


def test_invalid_advisor_algorithms_block_even_successful_turn():
    with TemporaryDirectory() as temp:
        owner, data, now, _ = graph(Path(temp), Transport())
        policy = {**owner.execution_policy, "mode": "ADVISOR_REQUIRED", "registered_algorithms": ["same", "same"]}
        r = ExpertShadowCoordinator(owner.registry, Transport(), None, policy).run(
            data, now, MemoryJournal(), "advisor"
        )
        assert not r["candidate_ready"]


def test_synthesis_binding_cannot_replace_selected_contract():
    with TemporaryDirectory() as temp:
        owner, data, now, binding = graph(Path(temp), Transport())
        replacement = {**binding, "hypothesis_ref": "different"}
        owner.transport = Transport(change={"main_synthesize": {"research_binding": replacement}})
        assert not owner.run(data, now, MemoryJournal(), "switch")["candidate_ready"]


def test_full_phase_stripped_policy_marker_cannot_use_legacy_requirements():
    with TemporaryDirectory() as temp:
        owner, data, now, _ = graph(Path(temp), Transport())
        candidate = owner.run(data, now, MemoryJournal(), "candidate")
        assert candidate["candidate_ready"]
        candidate.pop("strategy_data_policy_sha256")

        class Registry:
            def resolve(self, role, **kwargs):
                return None, {"role": role}

        full = FullPhaseCoordinator(None, Path(temp) / "unused", None, execution_policy=owner.execution_policy)
        full.registry = Registry()
        r = full.run(
            run_id=uuid4(),
            snapshot=data,
            candidate=candidate,
            account_id=EntityId.deterministic("simulation_account", "fixture"),
            strategy_ref="fixture:strategy",
            decision_scope="research",
            now=now,
        )
        assert r["reason"] == "VERSIONED_STRATEGY_DATA_ASSESSMENT_REQUIRED"
