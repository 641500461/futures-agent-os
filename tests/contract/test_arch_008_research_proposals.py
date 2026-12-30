"""Synthetic contract fixtures test proposal plumbing, never a trading edge."""

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from futures_agent_os.agent_orchestration.research_proposals import (
    candidate_research_gaps,
    proposal_semantic_key,
    validate_proposal,
)
from futures_agent_os.learning_review.arch_learning import digest, normalized
from futures_agent_os.research_experiment.mvp_r_003 import MvpR003ExperimentAdapter
from test_mvp_r_003_contracts import episode, hypothesis

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import run_arch_learning_worker as backend  # noqa: E402
import prepare_arch008_research_proposals as proposal_runner  # noqa: E402
import replay_arch008_frozen_proposal as replay_helper  # noqa: E402
from futures_agent_os.research_experiment.mvp_r_003.model_workloads import (  # noqa: E402
    ModelWorkloadReceipt,
    StructuredModelConfig,
)


@pytest.fixture
def prepared():
    now = datetime.now(UTC)
    config = backend.governed.frozen._validation_config()
    config = replace(config, signal_threshold=__import__("decimal").Decimal("0.010"))
    research = replace(
        episode(), instrument="SHFE.AG2606", dataset_ref=replace(episode().dataset_ref, uri="dataset://" + "a" * 64)
    )
    native = replace(hypothesis("native-original"), primary_metric="signal_accuracy")
    registration = {
        "instrument": "SHFE.AG2612",
        "strategy_ref": "grok-bot-discretionary-v1",
        "strategy_version": "existing-v1",
        "decision_scope": "prod-ag2612-simulation",
        "horizon": "daily-close",
        "research_episode_id": research.episode_id,
        "explicit_hypothesis": native.to_dict(),
        "criterion_policy": backend.CRITERION_POLICY,
    }
    plan = MvpR003ExperimentAdapter().instantiate(research, native, config, code_ref="test-only")
    binding = {
        "hypothesis_ref": native.identity,
        "strategy_ref": registration["strategy_ref"],
        "strategy_version": registration["strategy_version"],
        "scope": {"instrument": registration["instrument"], "decision_scope": registration["decision_scope"]},
        "horizon": registration["horizon"],
    }
    frozen = {
        "hypothesis": native.to_dict(),
        "plan": plan.to_dict(),
        "binding": binding,
        "registration": registration,
        "research_episode_input": research.to_dict(),
        "dataset_manifest_sha256": "a" * 64,
        "validation_config": config.content_sha256,
        "tradable": False,
        "promotion_allowed": False,
        "criterion_policy": backend.CRITERION_POLICY,
        "verdict_scope": "REGISTERED_RELATIVE_COMPARISONS_NOT_FREE_TEXT_HYPOTHESIS_TRUTH",
    }
    entry = normalized(
        {
            "research_binding": binding,
            "registration": registration,
            "prepared": frozen,
            "native_receipt": {"response_id": "fixture-only", "model": "gpt-6.1-sol", "reasoning_effort": "low"},
            "prepared_at": (now - timedelta(seconds=1)).isoformat(),
            "expires_at": (now + timedelta(hours=1)).isoformat(),
        }
    )
    return now, config, research, native, registration, entry


def test_native_identity_preserved_and_template_not_called(prepared, monkeypatch):
    _, config, research, native, registration, _ = prepared
    monkeypatch.setattr(backend.governed.frozen, "_template_hypothesis", lambda *args: pytest.fail("template fallback"))
    assert backend.registered_hypothesis(registration, research, config) == native


@pytest.mark.parametrize("change", ["missing_policy", "missing_hypothesis", "unknown_policy", "invert"])
def test_explicit_hypothesis_fails_closed_without_supported_policy(prepared, change):
    _, config, research, native, registration, _ = prepared
    registration = copy.deepcopy(registration)
    if change == "missing_policy":
        del registration["criterion_policy"]
    elif change == "missing_hypothesis":
        del registration["explicit_hypothesis"]
    elif change == "unknown_policy":
        registration["criterion_policy"] = "arbitrary-prose-is-truth"
    else:
        registration["explicit_hypothesis"] = replace(
            native, parameters=(("direction", "INVERT"), ("threshold", "0.010"))
        ).to_dict()
    with pytest.raises(ValueError, match="NEED_MORE_DATA"):
        backend.registered_hypothesis(registration, research, config)


def test_legacy_template_keeps_original_path(prepared, monkeypatch):
    _, config, research, native, _, _ = prepared
    monkeypatch.setattr(backend.governed.frozen, "_template_hypothesis", lambda *args: native)
    assert backend.registered_hypothesis({}, research, config) is native


@pytest.mark.parametrize("change", ["binding", "registration", "plan", "tradable", "policy"])
def test_catalog_rejects_inconsistent_freezes(prepared, change):
    entry = copy.deepcopy(prepared[-1])
    if change == "binding":
        entry["research_binding"]["hypothesis_ref"] = "different"
    elif change == "registration":
        entry["registration"]["strategy_version"] = "different"
    elif change == "plan":
        entry["prepared"]["plan"]["hypothesis_ref"] = "different"
    elif change == "tradable":
        entry["prepared"]["tradable"] = True
    else:
        entry["prepared"]["criterion_policy"] = "unknown"
    with pytest.raises(ValueError):
        validate_proposal(entry)


def test_catalog_valid_freeze_is_proposal_only(prepared):
    entry = prepared[-1]
    validate_proposal(entry)
    assert entry["prepared"]["tradable"] is False
    assert entry["prepared"]["promotion_allowed"] is False


@pytest.mark.parametrize("change", ["horizon", "metric", "market"])
def test_explicit_semantics_match_daily_supported_policy(prepared, change):
    _, config, research, native, registration, _ = prepared
    registration = copy.deepcopy(registration)
    if change == "horizon":
        registration["horizon"] = "1m-intraday"
    elif change == "metric":
        registration["explicit_hypothesis"] = replace(native, primary_metric="accuracy").to_dict()
    else:
        registration["explicit_hypothesis"] = replace(native, market_condition="invented").to_dict()
    with pytest.raises(ValueError, match="NEED_MORE_DATA"):
        backend.registered_hypothesis(registration, research, config)


def test_native_proposal_runner_preserves_rejections_and_freezes_before_experiment(prepared, monkeypatch):
    now, config, research, native, registration, _ = prepared
    selected = SimpleNamespace(contract=research, records=())
    monkeypatch.setattr(proposal_runner.governed, "_issue_shfe_episode", lambda episode_id: (selected, None, config))
    monkeypatch.setattr(backend.governed.frozen, "_template_hypothesis", lambda *args: pytest.fail("template fallback"))
    monkeypatch.setattr(
        MvpR003ExperimentAdapter, "execute_replay", lambda *args, **kwargs: pytest.fail("premature experiment")
    )
    inverted = replace(
        native, hypothesis_id="unsupported-invert", parameters=(("direction", "INVERT"), ("threshold", "0.010"))
    )
    receipt = ModelWorkloadReceipt(
        "hypothesis_generation", "fixture-only", "gpt-6.1-sol", "low", 1, 1, 0, 1, "1" * 64, "2" * 64
    )
    calls = []

    class Workloads:
        def generate_hypotheses(self, episode, model_config, *, validation_config):
            calls.append((episode, model_config))
            return (native, inverted), receipt

    record = {}
    catalog = proposal_runner.prepare_catalog(
        registration,
        workloads=Workloads(),
        model_config=StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60),
        expires_at=now + timedelta(hours=1),
        record=record,
    )
    assert len(calls) == 1
    assert len(catalog["entries"]) == 1
    assert catalog["entries"][0]["research_binding"]["hypothesis_ref"] == native.identity
    assert len(record["generated_hypotheses"]) == 2
    assert record["validation_failures"][0]["hypothesis_ref"] == inverted.identity
    assert record["generation_receipt"]["response_id"] == "fixture-only"


def test_daily_hypothesis_cannot_use_minute_bars_or_research_only_rights(prepared):
    entry = prepared[-1]
    binding = entry["research_binding"]
    snapshot = {
        "research_proposals": [entry],
        "research_bar_status": "READY",
        "research_bar_coverage": {"instrument": "SHFE.AG2612", "duration_seconds": 60},
        "research_fields": {
            field: {"duration_seconds": 60, "decision_eligible": True} for field in ("ohlcv", "volume", "open_interest")
        },
        "research_bar_permitted_uses": ["RESEARCH", "SIMULATION_DECISION"],
        "research_bar_decision_eligible": True,
    }
    assert "EXACT_DAILY" in candidate_research_gaps(snapshot, binding)[0]
    snapshot["research_bar_coverage"]["duration_seconds"] = 86400
    for field in snapshot["research_fields"].values():
        field["duration_seconds"] = 86400
    assert candidate_research_gaps(snapshot, binding) == []
    snapshot["research_bar_permitted_uses"] = ["RESEARCH"]
    assert "SIMULATION_DECISION_USE_REQUIRED" in candidate_research_gaps(snapshot, binding)[0]
    snapshot["research_bar_permitted_uses"] = ["RESEARCH", "SIMULATION_DECISION"]
    snapshot["research_fields"]["volume"]["decision_eligible"] = False
    assert "SIMULATION_DECISION_USE_REQUIRED" in candidate_research_gaps(snapshot, binding)[0]


def test_opaque_novel_binding_remains_research_not_executable_candidate(prepared):
    entry = prepared[-1]
    assert "EXACT_PREREGISTERED" in candidate_research_gaps({"research_proposals": [entry]}, {"new": "idea"})[0]
    assert "EXACT_PREREGISTERED" in candidate_research_gaps({"research_proposals": []}, entry["research_binding"])[0]
    assert candidate_research_gaps({}, None) == []  # Legacy research mechanism unchanged.


@pytest.mark.parametrize(
    "output,total,ok", [(4000, 32000, True), (4001, 5000, False), (1, 32001, True), (None, 10, False)]
)
def test_native_output_budget_is_locally_observed_not_claimed_provider_hard_cap(output, total, ok):
    record = {}
    response = {
        "usage": {
            "inputTokens": total - output if type(output) is int else None,
            "outputTokens": output,
            "totalTokens": total,
        },
        "item_types": ["agentMessage"],
        "final_texts": ["retained raw output"],
        "dynamic_tool_calls": [],
        "server_requests": [],
    }
    transport = proposal_runner.RecordingBoundedTransport(lambda request: response, record)
    if ok:
        assert transport({"max_output_tokens": 4000}) == response
    else:
        with pytest.raises(ValueError, match="NATIVE_RESEARCH_OBSERVED"):
            transport({"max_output_tokens": 4000})
    assert record["model_observation"] == response
    assert record["provider_hard_output_cap"] == "NOT_EXPOSED"


def native_response_item(native):
    item = native.to_dict()
    return {
        key: item[key]
        for key in (
            "family",
            "market_condition",
            "expected_observable",
            "falsification_condition",
            "supporting_evidence_refs",
            "strongest_counter_evidence_refs",
            "unknowns",
            "primary_metric",
            "control",
            "cost_assumption_ref",
        )
    } | dict(native.parameters)


def native_transport(value, seen):
    def call(request):
        seen.append(normalized(request))
        return {
            "response_id": "fixture-only-supported-contract",
            "status": "completed",
            "model_provider": "openai",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "item_types": ["agentMessage"],
            "final_texts": [json.dumps(value)],
            "dynamic_calls": [],
            "server_requests": [],
            "reroutes": [],
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2, "reasoningOutputTokens": 0},
            "latencyMs": 1,
        }

    return call


def test_supported_native_contract_is_declared_before_request_hash_and_does_not_change_generic(prepared):
    _, config, research, native, _, _ = prepared
    generic = copy.deepcopy(proposal_runner.HYPOTHESIS_SCHEMA)
    value = {
        "status": "PROPOSED",
        "reason": "Independent fixture research idea, not edge",
        "hypotheses": [native_response_item(native)],
    }
    seen = []
    workloads = proposal_runner.SupportedNativeWorkloads(native_transport(value, seen))
    result, receipt = workloads.generate_hypotheses(
        research, StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60), validation_config=config
    )
    assert len(result) == 1
    assert proposal_runner.HYPOTHESIS_SCHEMA == generic
    request = seen[0]
    policy = json.loads(request["input"])["compiler_policy"]
    assert policy["horizon"] == "daily-close"
    assert policy["supported_constraints"]["direction"] == ["FOLLOW"]
    assert policy["supported_constraints"]["primary_metric"] == ["signal_accuracy"]
    assert policy["supported_constraints"]["market_condition"] == [research.market_state]
    assert policy["supported_constraints"]["threshold"] == [format(config.signal_threshold, "f")]
    assert receipt.request_sha256 == digest(request)
    from futures_agent_os.adapters.provider_environment import empty_tool_environment_binding
    from futures_agent_os.adapters.arch008_native_research import compiled_task_request

    assert request["expected_provider_environment"] == empty_tool_environment_binding()
    compiled = compiled_task_request(
        research, StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60), validation_config=config
    )
    assert digest(compiled) == digest(request)
    assert receipt.request_sha256 == digest(compiled)
    old = dict(compiled)
    old.pop("expected_provider_environment")
    assert digest(old) != receipt.request_sha256


def test_supported_native_contract_can_legitimately_decline_without_forcing_ideas(prepared):
    _, config, research, _, _, _ = prepared
    seen = []
    workloads = proposal_runner.SupportedNativeWorkloads(
        native_transport(
            {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "No defensible supported idea", "hypotheses": []},
            seen,
        )
    )
    hypotheses, _ = workloads.generate_hypotheses(
        research, StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60), validation_config=config
    )
    assert hypotheses == ()
    assert len(seen) == 1


@pytest.mark.parametrize("change", ["invert", "metric", "market", "proposed_empty", "decline_nonempty"])
def test_supported_native_contract_rejects_out_of_language_or_contradictory_response(prepared, change):
    from jsonschema import ValidationError

    _, config, research, native, _, _ = prepared
    value = {"status": "PROPOSED", "reason": "Fixture reason", "hypotheses": [native_response_item(native)]}
    if change == "invert":
        value["hypotheses"][0]["direction"] = "INVERT"
    elif change == "metric":
        value["hypotheses"][0]["primary_metric"] = "accuracy"
    elif change == "market":
        value["hypotheses"][0]["market_condition"] = "arbitrary prose"
    elif change == "proposed_empty":
        value["hypotheses"] = []
    else:
        value["status"] = "DECLINE_NO_SUPPORTED_HYPOTHESIS"
    seen = []
    workloads = proposal_runner.SupportedNativeWorkloads(native_transport(value, seen))
    with pytest.raises((ValueError, ValidationError)):
        workloads.generate_hypotheses(research, StructuredModelConfig("gpt-6.1-sol", "low"), validation_config=config)
    assert len(seen) == 1  # No implicit retry or fallback.


def prose_variant(entry):
    """Different identity/prose, the same actual compiled test."""
    result = copy.deepcopy(entry)
    native = backend.HypothesisSpec.hydrate(result["prepared"]["hypothesis"])
    native = replace(
        native,
        hypothesis_id="different-words",
        expected_observable="Different wording",
        supporting_evidence_refs=("metric://2",),
    )
    result["prepared"]["hypothesis"] = native.to_dict()
    result["registration"]["explicit_hypothesis"] = native.to_dict()
    result["research_binding"]["hypothesis_ref"] = native.identity
    result["prepared"]["registration"] = result["registration"]
    result["prepared"]["binding"] = result["research_binding"]
    from futures_agent_os.research_experiment.mvp_r_003 import ExecutableExperimentPlan

    plan = ExecutableExperimentPlan.hydrate(result["prepared"]["plan"])
    result["prepared"]["plan"] = replace(plan, plan_id="different-plan-label", hypothesis_ref=native.identity).to_dict()
    return result


def fixture_rejected_payload(entry):
    """Typed static result fixture, not a fresh research execution."""
    from futures_agent_os.research_experiment.mvp_r_003.contracts import (
        ExperimentResultPacket,
        ExecutableExperimentPlan,
        ResearchFinalVerdict,
    )

    payload = json.loads((ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text())
    native = backend.HypothesisSpec.hydrate(entry["prepared"]["hypothesis"])
    plan = ExecutableExperimentPlan.hydrate(entry["prepared"]["plan"])
    packet = replace(ExperimentResultPacket.hydrate(payload["result"]), plan_ref=plan.identity)
    verdict = replace(
        ResearchFinalVerdict.hydrate(payload["verdict"]),
        hypothesis_ref=native.identity,
        falsification_condition=native.falsification_condition,
        result_refs=(packet.identity,),
    )
    payload.update(
        hypothesis=normalized(native.to_dict()),
        plan=normalized(plan.to_dict()),
        result=normalized(packet.to_dict()),
        verdict=normalized(verdict.to_dict()),
        dataset_manifest_sha256=entry["prepared"]["dataset_manifest_sha256"],
        criterion_policy=backend.CRITERION_POLICY,
        verdict_scope=entry["prepared"]["verdict_scope"],
    )
    payload["source_code_ref"] = plan.code_ref
    del payload["content_sha256"]
    payload["content_sha256"] = digest({key: value for key, value in payload.items() if key != "recorded_at"})
    return payload


def test_semantic_identity_ignores_wording_evidence_and_plan_labels_but_binds_compiled_policy(prepared):
    entry = prepared[-1]
    variant = prose_variant(entry)
    validate_proposal(variant)
    assert variant["research_binding"] != entry["research_binding"]
    assert proposal_semantic_key(variant) == proposal_semantic_key(entry)
    from futures_agent_os.research_experiment.mvp_r_003 import ExecutableExperimentPlan

    plan = ExecutableExperimentPlan.hydrate(variant["prepared"]["plan"])
    variant["prepared"]["plan"] = replace(plan, train_bars=plan.train_bars + 1).to_dict()
    assert proposal_semantic_key(variant) != proposal_semantic_key(entry)


def test_replay_verification_binds_original_bytes_and_design_before_any_tool(prepared, tmp_path, monkeypatch):
    import hashlib

    entry = prepared[-1]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"schema_version": "arch008-research-proposals/1", "entries": [entry]}))
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    calls = []

    class Backend:
        def __init__(self, registration):
            pass

        def prepare(self, source):
            calls.append("prepare")
            return entry["prepared"]

        def run(self, frozen):
            pytest.fail("verification must not execute tools")

    monkeypatch.setattr(replay_helper, "GovernedReplayBackend", Backend)
    verified, _ = replay_helper.verify_frozen(
        path, expected_sha256=checksum, hypothesis_ref=entry["research_binding"]["hypothesis_ref"]
    )
    assert verified == entry and calls == ["prepare"]
    with pytest.raises(ValueError, match="SHA256_MISMATCH"):
        replay_helper.verify_frozen(
            path, expected_sha256="0" * 64, hypothesis_ref=entry["research_binding"]["hypothesis_ref"]
        )
    assert calls == ["prepare"]
    monkeypatch.setattr(Backend, "prepare", lambda self, source: {"different": "design"})
    with pytest.raises(ValueError, match="CHANGED_BEFORE_TOOLS"):
        replay_helper.verify_frozen(
            path, expected_sha256=checksum, hypothesis_ref=entry["research_binding"]["hypothesis_ref"]
        )


def test_generation_retains_both_outputs_but_deduplicates_same_compiled_test(prepared, monkeypatch):
    now, config, research, native, registration, _ = prepared
    selected = SimpleNamespace(contract=research, records=())
    monkeypatch.setattr(proposal_runner.governed, "_issue_shfe_episode", lambda episode_id: (selected, None, config))
    second = replace(native, hypothesis_id="wording-only", expected_observable="Other prose, same executable test")
    receipt = ModelWorkloadReceipt("fixture", "fixture-only", "gpt-6.1-sol", "low", 1, 1, 0, 1, "1" * 64, "2" * 64)
    workloads = SimpleNamespace(generate_hypotheses=lambda *args, **kwargs: ((native, second), receipt))
    record = {}
    catalog = proposal_runner.prepare_catalog(
        registration,
        workloads=workloads,
        model_config=StructuredModelConfig("gpt-6.1-sol", "low"),
        expires_at=now + timedelta(hours=1),
        record=record,
    )
    assert len(record["generated_hypotheses"]) == 2
    assert len(catalog["entries"]) == 1
    assert record["validation_failures"][0]["reason"] == "RESEARCH_PROPOSAL_SEMANTIC_DUPLICATE"


def test_replay_preserves_exact_reject_and_calls_five_tool_backend_once():
    payload = json.loads((ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text())
    payload.update(
        criterion_policy=backend.CRITERION_POLICY,
        verdict_scope="REGISTERED_RELATIVE_COMPARISONS_NOT_FREE_TEXT_HYPOTHESIS_TRUTH",
    )
    del payload["content_sha256"]
    payload["content_sha256"] = digest({key: value for key, value in payload.items() if key != "recorded_at"})
    entry = {"prepared": {key: payload[key] for key in ("hypothesis", "plan", "criterion_policy", "verdict_scope")}}
    calls = []
    fake = SimpleNamespace(run=lambda frozen: calls.append(frozen) or payload)
    record = {}
    result = replay_helper.replay_frozen(entry, fake, record=record)
    assert len(calls) == 1
    assert result == payload and record["experiment_observation"] == payload
    assert result["verdict"]["verdict"] == "REJECT"


def test_installed_config_can_project_bars_without_native_proposals(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from futures_agent_os.adapters import tqsdk_research_bars
    from futures_agent_os.agent_orchestration.research_proposals import InstalledResearchProjection

    clock = datetime(2026, 11, 18, tzinfo=UTC)
    calls = []

    def read(connection, root, **request):
        calls.append((root, request))
        return {"research_bar_status": "NEED_MORE_DATA", "research_bars": []}

    monkeypatch.setattr(tqsdk_research_bars, "read_research_bars", read)
    projection = InstalledResearchProjection(
        account_id="account",
        strategy_ref="strategy",
        bar_config={"root": str(tmp_path), "duration_seconds": 300, "min_bars": 3, "max_bars": 16},
        proposals_enabled=False,
    )
    assert projection(None, SimpleNamespace(instrument="DCE.M2701"), clock) == {
        "research_bar_status": "NEED_MORE_DATA",
        "research_bars": [],
        "research_fields": {},
    }
    assert calls == [
        (
            tmp_path,
            {
                "instrument": "DCE.M2701",
                "as_of": clock,
                "duration_seconds": 300,
                "min_bars": 3,
                "max_bars": 16,
            },
        )
    ]


def test_multicadence_projection_preserves_independent_status_rights_and_phase(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta
    from futures_agent_os.adapters import tqsdk_research_bars
    from futures_agent_os.agent_orchestration.research_proposals import InstalledResearchProjection

    clock = datetime(2026, 11, 18, 6, tzinfo=UTC)
    phase = {"phase_start": clock - timedelta(hours=1), "phase_end": clock + timedelta(hours=1)}
    event = SimpleNamespace(instrument="DCE.LH2701", decision_scope="configured-simulation", **phase)
    calls = []
    row = {"source_ref": "research-bar:1m-only", "available_at": clock.isoformat(), "volume": "7", "close_oi": "11"}

    def read(connection, root, **request):
        calls.append((connection, root, request))
        ready = request["duration_seconds"] == 60
        return {
            "research_bar_status": "READY" if ready else "NEED_MORE_DATA",
            "research_bars": [row, row] if ready else [],
            "research_bar_source_refs": [row["source_ref"]] if ready else [],
            "research_bar_permitted_uses": ["RESEARCH", "SIMULATION_DECISION"] if ready else [],
            "research_bar_decision_eligible": ready,
            "research_bar_coverage": {
                "duration_seconds": request["duration_seconds"],
                "age_seconds": 120 if ready else None,
            },
            "research_bar_execution_authority": False,
        }

    monkeypatch.setattr(tqsdk_research_bars, "read_research_bars", read)
    config = {
        "root": str(tmp_path),
        "selection_scope": "EVENT_PHASE",
        "primary_duration_seconds": 60,
        "series": [{"duration_seconds": value, "min_bars": 2, "max_bars": 40} for value in (60, 300)],
    }
    projection = InstalledResearchProjection(
        account_id="account",
        strategy_ref="strategy",
        bar_config=config,
        proposals_enabled=False,
        instrument=event.instrument,
        decision_scope=event.decision_scope,
    )
    connection = object()
    result = projection(connection, event, clock)
    assert [call[2]["duration_seconds"] for call in calls] == [60, 300]
    assert all(call[0] is connection and call[2]["as_of"] == clock for call in calls)
    assert all({key: call[2][key] for key in phase} == phase for call in calls)
    assert result["research_bar_status"] == result["research_bar_series"]["60"]["research_bar_status"] == "READY"
    missing = result["research_bar_series"]["300"]
    assert missing["research_bar_status"] == "NEED_MORE_DATA" and missing["research_fields"] == {}
    assert missing["research_bar_decision_eligible"] is False
    assert result["research_fields"]["volume"]["duration_seconds"] == 60
    assert result["research_fields"]["volume"]["decision_eligible"] is True
    assert result["research_bar_coverage"]["age_seconds"] == 120
    with pytest.raises(ValueError, match="EXACT_CONFIGURED"):
        projection(
            connection, SimpleNamespace(instrument="DCE.I2701", decision_scope=event.decision_scope, **phase), clock
        )
    for bad in (
        {**config, "selection_scope": "ANY_HISTORY"},
        {**config, "primary_duration_seconds": 86400},
        {**config, "duration_seconds": 60},
        {**config, "series": [config["series"][0], config["series"][0]]},
        {**config, "series": [{"duration_seconds": 60, "min_bars": 2, "max_bars": 121}]},
    ):
        with pytest.raises(ValueError, match="BOUNDED_PHASE_SCOPED"):
            InstalledResearchProjection(account_id="account", strategy_ref="strategy", bar_config=bad)
