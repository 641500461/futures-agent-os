"""Provider fixtures exercise applicability without creating strategy activation."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
import json

import pytest

from test_arch_003_experts import MemoryJournal, Transport, registry, snapshot
from test_arch_008_strategy_data_requirements import contract, snapshot as data_snapshot
from futures_agent_os.agent_orchestration.arch_experts import (
    DATA_ROLES,
    ExpertProfile,
    ExpertShadowCoordinator,
    canonical,
    digest,
    invoke,
    prompt,
)


def graph(tmp_path, transport, *, requires_research=False, requires_regime=False, registered=True):
    now = datetime.now(UTC)
    installed = registry(tmp_path, now)
    root = json.loads(installed.path.read_text())
    for role in DATA_ROLES:
        item = root["profiles"][role]
        profile = replace(ExpertProfile(**item["config"]), revision=6)
        receipt = invoke(profile, item["qualification"]["input"], Transport())
        assert receipt["status"] == "COMPLETED"
        root["profiles"][role] = {"config": asdict(profile), "qualification": receipt}
    root["activation"]["profiles_sha256"] = digest(
        {key: value["qualification"]["profile_sha256"] for key, value in root["profiles"].items()}
    )
    installed.path.write_text(canonical(root))
    binding = {
        "hypothesis_ref": "fixture:hypothesis",
        "strategy_ref": "fixture:strategy",
        "strategy_version": "1",
        "horizon": "fixture:horizon",
        "scope": {"instrument": "fixture:instrument", "decision_scope": "research"},
    }
    data = snapshot(now)
    data.update(
        source="qualified_ram_q4_bid_ask_quotes",
        instrument="fixture:instrument",
        trading_day="2026-11-12",
        session_id="afternoon",
    )
    quotes = data_snapshot()["research_fields"]["quotes"]
    quotes.update(
        instrument="fixture:instrument",
        available_at=now.isoformat(),
        sample_times=[
            (now.replace(second=0, microsecond=0) - __import__("datetime").timedelta(minutes=1)).isoformat(),
            now.replace(second=0, microsecond=0).isoformat(),
        ],
    )
    data["research_fields"] = {"quotes": quotes}
    declared = replace(
        contract(),
        strategy_ref="fixture:strategy",
        horizon="fixture:horizon",
        instrument="fixture:instrument",
        decision_scope="research",
        hypothesis_ref="fixture:hypothesis",
        requires_research=requires_research,
        requires_regime=requires_regime,
    )
    policy = {
        "mode": "DETERMINISTIC",
        "registered": True,
        "policy_ref": "fixture:policy",
        "version": 1,
        "strategy_data_contracts": [asdict(declared)] if registered else [],
    }
    # Presence of an unrelated empty daily catalog must not force quote candidates onto daily OHLCV.
    data["research_proposals"] = []
    owner = ExpertShadowCoordinator(installed, transport, None, policy)
    return owner, data, now, binding


def test_background_defer_and_regime_do_not_skip_research_or_block_candidate(tmp_path):
    transport = Transport(change={"market_regime": {"decision": "DEFER"}, "research": {"decision": "DEFER"}})
    owner, data, now, _ = graph(tmp_path, transport)
    result = owner.run(data, now, MemoryJournal(), "independent")
    assert result["candidate_ready"], result
    assert "research" in transport.calls
    assert transport.inputs["research"]["upstream"] == {}
    assert set(transport.inputs["strategy"]["upstream"]) == set()
    assert result["background_research_outcome"]["research"]["decision"] == "DEFER"
    assert result["strategy_data_assessment"]["gaps"] == []


def test_bound_research_and_required_regime_still_block(tmp_path):
    transport = Transport(change={"research": {"decision": "DEFER"}})
    owner, data, now, binding = graph(tmp_path, transport, requires_research=True)
    assert not owner.run(data, now, MemoryJournal(), "bound-role")["candidate_ready"]
    data["research_experiment_results"] = [{"binding": binding, "verdict": "NEED_MORE_DATA"}]
    assert owner.run(data, now, MemoryJournal(), "bound-gap")["strategy_data_assessment"]["gaps"]


@pytest.mark.parametrize("role", ["strategy", "pre_trade_critic", "portfolio", "risk_analyst"])
def test_mandatory_provider_failure_remains_blocking(tmp_path, role):
    class Fail(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise RuntimeError("fixture provider unavailable")
            return super().__call__(request)

    owner, data, now, _ = graph(tmp_path, Fail())
    assert not owner.run(data, now, MemoryJournal(), role)["candidate_ready"]


def test_background_provider_failure_and_unknown_contract_are_distinct(tmp_path):
    class Fail(Transport):
        def __call__(self, request):
            if "role=research." in request["instructions"]:
                raise TimeoutError("fixture background provider timed out")
            return super().__call__(request)

    owner, data, now, _ = graph(tmp_path, Fail())
    result = owner.run(data, now, MemoryJournal(), "background-timeout")
    assert result["candidate_ready"], result
    assert result["background_research_outcome"]["research"]["status"] == "FAILED"
    owner, data, now, _ = graph(tmp_path, Transport(), registered=False)
    result = owner.run(data, now, MemoryJournal(), "unknown")
    assert not result["candidate_ready"]
    assert result["strategy_data_assessment"]["status"] == "NO_ELIGIBLE_CANDIDATE"


def test_mandatory_critic_and_owner_risk_cannot_be_waived(tmp_path):
    owner, data, now, _ = graph(tmp_path, Transport(change={"pre_trade_critic": {"critic_verdict": "DEFER"}}))
    assert not owner.run(data, now, MemoryJournal(), "critic")["candidate_ready"]
    del data["risk_facts"]
    assert not owner.run(data, now, MemoryJournal(), "risk")["candidate_ready"]


def test_legacy_prompt_preserved_and_new_prompt_explicitly_scopes_background():
    assert "arch008-strategy-data/1" not in prompt("main_select", 5)
    assert "arch008-strategy-data/1" in prompt("main_select", 6)
    for role in {"portfolio", "pre_trade_critic", "risk_analyst", "execution_advisor"}:
        assert prompt(role, 5) == prompt(role, 6)


@pytest.mark.parametrize("decision", ["DEFER", "PROVIDER_FAILURE"])
def test_registered_execution_advisor_cannot_be_treated_as_background(tmp_path, decision):
    class Advisor(Transport):
        def __call__(self, request):
            if "role=execution_advisor." in request["instructions"] and decision == "PROVIDER_FAILURE":
                raise TimeoutError("required advisor unavailable")
            return super().__call__(request)

    transport = Advisor(change={"execution_advisor": {"decision": "DEFER"}})
    owner, data, now, _ = graph(tmp_path, transport)
    policy = {**owner.execution_policy, "mode": "ADVISOR_REQUIRED", "registered_algorithms": ["market", "limit"]}
    owner = ExpertShadowCoordinator(owner.registry, transport, None, policy)
    result = owner.run(data, now, MemoryJournal(), "required-advisor")
    assert not result["candidate_ready"], result
    assert "execution_advisor" in result["strategy_data_assessment"]["required_roles"]
    assert "execution_advisor" not in result["background_research_outcome"]


def test_background_execution_is_not_a_dependency_of_mandatory_chain(tmp_path):
    from threading import Event

    risk_finished = Event()

    class Concurrent(Transport):
        def __call__(self, request):
            if "role=research." in request["instructions"]:
                assert risk_finished.wait(2), "background research blocked mandatory chain"
            if "role=risk_analyst." in request["instructions"]:
                risk_finished.set()
            assert request["timeout_seconds"] <= 65
            return super().__call__(request)

    owner, data, now, _ = graph(tmp_path, Concurrent())
    result = owner.run(data, now, MemoryJournal(), "independent-budgets")
    assert result["candidate_ready"], result
    assert result["graph_budget"]["max_wall_seconds"] == 120
    assert result["graph_budget"]["max_model_calls"] == 9


def test_full_phase_recomputes_policy_and_rejects_candidate_self_assertions(tmp_path):
    from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseCoordinator
    from futures_agent_os.shared_kernel import EntityId
    from uuid import uuid4

    owner, data, now, _ = graph(tmp_path, Transport())
    candidate = owner.run(data, now, MemoryJournal(), "candidate")
    assert candidate["candidate_ready"]

    class FakeRegistry:
        def resolve(self, role, **kwargs):
            return None, {"role": role}

    full = FullPhaseCoordinator(None, tmp_path / "unused", None, execution_policy=owner.execution_policy)
    full.registry = FakeRegistry()
    candidate["strategy_data_assessment"]["gaps"] = []
    candidate["strategy_data_assessment"]["required_roles"] = []
    result = full.run(
        run_id=uuid4(),
        snapshot=data,
        candidate=candidate,
        account_id=EntityId.deterministic("simulation_account", "fixture"),
        strategy_ref="fixture:strategy",
        decision_scope="research",
        now=now,
    )
    assert result["decision"] == "DEFER"
    assert result["reason"] == "CURRENT_STRATEGY_DATA_REQUIREMENTS_UNSATISFIED"


def test_candidate_contract_policy_is_runtime_identity_input():
    from pathlib import Path
    from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry

    policy = json.loads((Path(__file__).parents[1] / "fixtures/arch008-strategy-data-policy.json").read_text())
    baseline = {key: value for key, value in policy.items() if key != "strategy_data_contracts"}
    assert digest(policy) != digest(baseline)
    registered = StrategyDataRegistry.from_policy(policy).contracts
    assert {item.instrument for item in registered} == {"DCE.LH2701", "DCE.I2701"}
    assert all(
        item.decision_scope == "main-lh-i-simulation"
        and item.horizon == "intraday"
        and item.requirements[0].min_samples == 2
        and item.requirements[0].max_age_seconds == 90
        for item in registered
    )


@pytest.mark.usefixtures("frozen_provider_home")
def test_all_45_legacy_prompt_schema_tool_and_budget_contracts_match_frozen_baseline():
    from pathlib import Path

    baseline = json.loads((Path(__file__).parents[1] / "fixtures/arch008-legacy-expert-contracts.json").read_text())
    assert len(baseline) == 45
    for key, expected in baseline.items():
        role, revision = key.split(":")
        actual = ExpertProfile(
            role, role, int(revision), "gpt-6.1-sol", "low", "/bin/echo", max_tokens=32_000
        ).payload()
        assert {field: actual[field] for field in expected} == expected


@pytest.mark.parametrize("decision", ["NO_TRADE", "DEFER"])
def test_no_strategy_candidate_skips_entire_review_chain_without_dependency_errors(tmp_path, decision):
    transport = Transport(change={"strategy": {"decision": decision}})
    owner, data, now, _ = graph(tmp_path, transport)
    result = owner.run(data, now, MemoryJournal(), "strategy-no-candidate")
    executions = {item["task"]["task_key"]: item for item in result["fan_in"]["executions"]}
    assert result["strategy_data_assessment"]["status"] == "DATA_SUFFICIENT"
    assert executions["strategy"]["status"] == "DEFERRED"
    assert not result["candidate_ready"]
    for role in ("pre_trade_critic", "portfolio", "risk_analyst"):
        assert executions[role]["status"] == "SKIPPED", executions[role]
        assert executions[role]["reason"] == "dependency did not produce a usable artifact"
        assert executions[role]["usage"]["tokens"] == 0
        assert executions[role]["usage"]["compute_units"] == 0
        assert role not in transport.calls
    assert "main_synthesize" in transport.calls
    assert not any(item["status"] == "FAILED" for item in executions.values())


def test_successful_required_review_chain_retains_upstream_artifact_references(tmp_path):
    transport = Transport()
    owner, data, now, _ = graph(tmp_path, transport)
    result = owner.run(data, now, MemoryJournal(), "successful-required-chain")
    executions = {item["task"]["task_key"]: item for item in result["fan_in"]["executions"]}
    assert result["candidate_ready"]
    for role in ("strategy", "pre_trade_critic", "portfolio", "risk_analyst"):
        assert executions[role]["status"] == "COMPLETED"
        upstream = transport.inputs[role]["upstream"]
        assert set(upstream) == set(executions[role]["task"]["dependencies"])
        for item in upstream.values():
            assert item["ref"] in result["artifact_registry"]
            assert item["output"] == result["artifact_registry"][item["ref"]]["output"]


@pytest.mark.parametrize("role", ["strategy", "pre_trade_critic", "portfolio", "risk_analyst"])
def test_actual_required_failure_remains_visible_without_spurious_downstream_failures(tmp_path, role):
    class Fail(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise RuntimeError("actual required provider failure")
            return super().__call__(request)

    owner, data, now, _ = graph(tmp_path, Fail())
    result = owner.run(data, now, MemoryJournal(), "actual-required-failure")
    executions = {item["task"]["task_key"]: item for item in result["fan_in"]["executions"]}
    assert not result["candidate_ready"]
    assert executions[role]["status"] == "FAILED"
    assert {key for key, item in executions.items() if item["status"] == "FAILED"} == {role}
