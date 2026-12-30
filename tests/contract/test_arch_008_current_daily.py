"""Synthetic current-source contracts; no provider or actual experiment calls."""

from datetime import UTC, datetime, timedelta
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
from decimal import Decimal
import pytest

from futures_agent_os.research_experiment import current_ag_daily as current
from futures_agent_os.research_experiment.mvp_validation import DatasetAuthorizationAuthority
from futures_agent_os.reference_market_data import dataset_manifest_sha256, sha256_digest
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from test_arch_008_research_proposals import backend
from test_mvp_r_003_contracts import hypothesis as synthetic_hypothesis
from test_arch_008_research_proposals import proposal_runner, native_transport
import prepare_arch008_current_proposal as current_cli


@pytest.fixture
def source(monkeypatch):
    as_of = datetime(2026, 11, 4, 16, tzinfo=UTC)
    latest = as_of.replace(hour=7)
    source_ref = "research-bar:" + str(EntityId.deterministic("dataset", "synthetic-current-test"))
    bars = [
        {
            "end": (latest - timedelta(days=39 - i)).isoformat(),
            "trading_date": (latest - timedelta(days=39 - i)).date().isoformat(),
            "provider_label_ns": str(i),
            "available_at": (as_of - timedelta(seconds=2)).isoformat(),
            "ingested_at": (as_of - timedelta(seconds=1)).isoformat(),
            "published_at": (as_of - timedelta(microseconds=1)).isoformat(),
            "source_ref": source_ref,
            "manifest_sha256": "a" * 64,
            "open": str(100 + i),
            "high": str(102 + i),
            "low": str(99 + i),
            "close": str(101 + i),
            "volume": "10",
            "open_oi": "100",
            "close_oi": "101",
        }
        for i in range(40)
    ]
    facts = {
        "research_bar_status": "READY",
        "research_bars": bars,
        "research_bar_permitted_uses": ["RESEARCH", "BACKTEST", "LOCAL_RAW_RETENTION"],
    }
    monkeypatch.setattr(current, "read_research_bars", lambda *args, **kwargs: facts)

    def build(instrument="SHFE.AG2612"):
        return current.build_current_daily_dataset(
            None,
            Path("synthetic-fixture-only"),
            instrument=instrument,
            as_of=RecordedAt.from_datetime(as_of),
            latest_closed_at=RecordedAt.from_datetime(latest),
            calendar_ref="calendar:synthetic-test-only",
        )

    return build, facts, as_of


def authority_for(source):
    manifest_hash = dataset_manifest_sha256(source.dataset.manifest)
    return DatasetAuthorizationAuthority(
        "arch008.test-current",
        b"synthetic-fixture-key-not-secret-0000",
        {manifest_hash: "c" * 64},
        frozenset({sha256_digest(b"synthetic-denylist-sentinel")}),
        frozenset({current.NORMALIZER}),
    )


def test_exact40_current_dataset_is_available_now_and_single_market_research_not_fake_roster(source):
    build, _, as_of = source
    dataset = build()
    assert len(dataset.records) == 40
    assert dataset.dataset.manifest.as_of.value == as_of
    assert all(row.available_time.value > row.event_time.value for row in dataset.records)
    assert dataset.dataset.manifest.provenance.source_uri == "tqsdk://kline/SHFE.ag2612"
    config = backend.governed.frozen._validation_config()
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=config,
        cost_assumption_ref="cost:registered-current-scenario",
        rule_ref="rule:actual-AG",
    )
    assert episode.view.instrument_id == "SHFE.AG2612"
    assert episode.view.as_of.value == as_of
    assert episode.view.market_cutoff == dataset.records[-1].event_time
    assert episode.contract.future_result_present is False
    assert "NON_EVALUATION_RETROSPECTIVE_RESEARCH_ONLY" in episode.contract.warnings


@pytest.mark.parametrize("change", ["five_bars", "research_only", "future_publication", "stale_last_day"])
def test_current_source_rejects_insufficient_or_unlicensed_future_or_stale_data(source, change):
    build, facts, as_of = source
    if change == "five_bars":
        facts["research_bars"] = facts["research_bars"][-5:]
    elif change == "research_only":
        facts["research_bar_permitted_uses"] = ["RESEARCH", "LOCAL_RAW_RETENTION"]
    elif change == "future_publication":
        facts["research_bars"][-1]["published_at"] = (as_of + timedelta(seconds=1)).isoformat()
    else:
        facts["research_bars"][-1]["end"] = (as_of - timedelta(days=1)).isoformat()
    with pytest.raises(ValueError):
        build()


def test_current_authority_cannot_reuse_unapproved_manifest_or_normalizer(source):
    dataset = source[0]()
    authority = DatasetAuthorizationAuthority(
        "arch008.test-current",
        b"synthetic-fixture-key-not-secret-0000",
        {},
        frozenset({sha256_digest(b"denylist")}),
        frozenset({current.NORMALIZER}),
    )
    with pytest.raises(PermissionError):
        current.issue_current_daily_episode(
            dataset,
            authority=authority,
            provider_contract_sha256="c" * 64,
            config=backend.governed.frozen._validation_config(),
            cost_assumption_ref="cost:registered",
            rule_ref="rule:actual",
        )


def test_new_current_plan_binds_stopped_treatment_policy_before_tools(source, monkeypatch):
    dataset = source[0]()
    config = backend.governed.frozen._validation_config()
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=config,
        cost_assumption_ref="cost:registered-current-scenario",
        rule_ref="rule:actual-AG",
        advisory_horizon={
            "last_completed_close": dataset.records[-1].event_time.to_dict()["recorded_at"],
            "target_close": "2026-11-05T07:00:00Z",
            "target_trading_date": "2026-11-05",
            "as_of": dataset.dataset.manifest.as_of.to_dict()["recorded_at"],
            "calendar_sha256": "fixture-only",
        },
    )
    hypothesis = replace(
        synthetic_hypothesis("current-fixture-only"),
        market_condition=episode.contract.market_state,
        parameters=(("direction", "FOLLOW"), ("threshold", format(config.signal_threshold, "f"))),
        primary_metric="signal_accuracy",
        cost_assumption_ref=episode.contract.cost_ref.uri,
        supporting_evidence_refs=(episode.contract.market_snapshot_ref.uri,),
        strongest_counter_evidence_refs=(episode.contract.feature_ref.uri,),
    )
    monkeypatch.setattr(
        current.MvpR003ExperimentAdapter, "execute_replay", lambda **kwargs: pytest.fail("no tools before gate")
    )
    prepared = current.prepare_current_plan(episode, hypothesis, code_ref="test-only")
    assert prepared["criterion_policy"] == current.CURRENT_POLICY
    assert prepared["criterion_parameters"]["minimum_evaluated_folds"] == 2
    assert prepared["strategy_qualification"] is False
    assert "stop after 2 consecutive OOS folds" in prepared["plan"]["stop_rule"]


def test_stopped_policy_uses_only_matching_retained_fold_metrics_and_controls():
    metrics = {
        "signal_accuracy": "1",
        "counterfactual_signal_accuracy": "0",
        "stressed_net_return": "999",
        "counterfactual_stressed_net_return": "-999",
        "positive_fold_ratio": "1",
    }
    for i in (1, 2):
        metrics.update(
            {
                f"fold_{i}_signal_count": "5",
                f"fold_{i}_signal_accuracy": "0.2",
                f"fold_{i}_counterfactual_signal_accuracy": "0.8",
                f"fold_{i}_proxy_net_return": "-0.1",
                f"fold_{i}_counterfactual_net_return": "0.1",
            }
        )
    metrics.update(fold_3_signal_count="5", fold_3_signal_accuracy="1", fold_3_proxy_net_return="999")
    decision = current.stopped_policy_decision(
        SimpleNamespace(metric_map=metrics, fold_count=2), backend.governed.frozen._validation_config()
    )
    assert decision["policy_verdict"] == "REJECT"
    assert decision["oos_signal_count"] == 10
    assert Decimal(decision["stopped_oos_metrics"]["signal_accuracy"]) == Decimal("0.2")
    assert Decimal(decision["stopped_oos_metrics"]["stressed_net_return"]) < 0
    assert decision["stopped_oos_metrics"]["positive_fold_ratio"] == "0"


@pytest.mark.parametrize("folds,count", [(0, 0), (1, 5), (2, 0), (2, 1)])
def test_zero_or_insufficient_stopped_evidence_is_need_more_data(folds, count):
    metrics = {f"fold_{i}_signal_count": str(count) for i in range(1, folds + 1)}
    assert (
        current.stopped_policy_decision(
            SimpleNamespace(metric_map=metrics, fold_count=folds), backend.governed.frozen._validation_config()
        )["policy_verdict"]
        == "NEED_MORE_DATA"
    )


def test_current_generation_request_declares_stopping_and_dated_horizon_before_call(source):
    from futures_agent_os.research_experiment.mvp_r_003.model_workloads import StructuredModelConfig
    import json

    seen = []
    workload = proposal_runner.SupportedNativeWorkloads(
        native_transport(
            {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "No supported current idea", "hypotheses": []}, seen
        )
    )
    horizon = {
        "last_completed_close": "2026-11-04T07:00:00Z",
        "target_close": "2026-11-05T07:00:00Z",
        "target_trading_date": "2026-11-05",
        "calendar_sha256": "fixture-calendar",
    }
    dataset = source[0]()
    config = backend.governed.frozen._validation_config()
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=config,
        cost_assumption_ref="cost:scenario",
        rule_ref="rule:actual",
        advisory_horizon=horizon,
    )
    hypotheses, _ = workload.generate_hypotheses(
        episode.contract,
        StructuredModelConfig("gpt-6.1-sol", "low"),
        validation_config=backend.governed.frozen._validation_config(),
        criterion_policy=current.CURRENT_POLICY,
        advisory_horizon=horizon,
        observation_evidence=current.current_observation_evidence(episode),
    )
    policy = json.loads(seen[0]["input"])["compiler_policy"]
    assert hypotheses == ()
    assert policy["advisory_horizon"] == horizon
    assert policy["stop_rule"]["consecutive_failed_folds"] == 2
    assert policy["criterion_parameters"]["minimum_oos_signals"] == 5
    assert policy["model_holdout_or_forward_evidence"] is False
    assert len(json.loads(seen[0]["input"])["observation_evidence"]["rows"]) == 40
    assert seen[0]["tools"] == []


def test_current_expiry_is_dated_calendar_close_not_24_hour_rollforward():
    stage = {"advisory_horizon": {"target_close": "2026-11-05T07:00:00Z"}}
    current_cli.validate_current_expiry(stage, datetime(2026, 11, 5, 7, tzinfo=UTC))
    with pytest.raises(ValueError, match="CANONICAL_TARGET_CLOSE"):
        current_cli.validate_current_expiry(stage, datetime(2026, 11, 5, 7, 0, 1, tzinfo=UTC))


def test_observation_projection_matches_all40_native_values_once_without_future_labels(source):
    from dataclasses import replace

    dataset = source[0]()
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=backend.governed.frozen._validation_config(),
        cost_assumption_ref="cost:scenario",
        rule_ref="rule:actual",
    )
    observed = current.current_observation_evidence(episode)
    assert observed["rows"] == [[record.values[field] for field in observed["columns"]] for record in episode.records]
    assert len(observed["rows"]) == 40
    assert len(observed["provenance"]["source_refs"]) == 1
    assert observed["provenance"]["available_as_of"] == episode.view.as_of.to_dict()["recorded_at"]
    assert observed["provenance"]["market_cutoff"] == episode.view.market_cutoff.to_dict()["recorded_at"]
    assert observed["registered_cost_scenario"]["interpretation"] == "SCENARIO_ASSUMPTIONS_NOT_HISTORICAL_FEE_TRUTH"
    assert observed["deterministic_regime_scores"] == [
        [state.value, str(value)] for state, value in current.replay_market_state_scores(episode.records)
    ]
    assert set(observed["columns"]) == {"trading_date", "open", "high", "low", "close", "volume", "open_oi", "close_oi"}
    assert not any(
        key in str(observed).lower() for key in ("signal_accuracy", "pnl", "counterfactual", "next_close_label")
    )
    future = replace(
        episode.records[-1], available_time=RecordedAt.from_datetime(episode.view.as_of.value + timedelta(seconds=1))
    )
    with pytest.raises(ValueError, match="FUTURE_OR_SCOPE"):
        current.current_observation_evidence(replace(episode, records=(*episode.records[:-1], future)))


def test_valid_changed_observation_changes_actual_native_request_hash(source):
    from futures_agent_os.research_experiment.mvp_r_003.model_workloads import StructuredModelConfig

    build, facts, _ = source

    def requested():
        dataset = build()
        episode = current.issue_current_daily_episode(
            dataset,
            authority=authority_for(dataset),
            provider_contract_sha256="c" * 64,
            config=backend.governed.frozen._validation_config(),
            cost_assumption_ref="cost:scenario",
            rule_ref="rule:actual",
        )
        observed = current.current_observation_evidence(episode)
        seen = []
        workloads = proposal_runner.SupportedNativeWorkloads(
            native_transport(
                {"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "Fixture decline", "hypotheses": []}, seen
            )
        )
        _, receipt = workloads.generate_hypotheses(
            episode.contract,
            StructuredModelConfig("gpt-6.1-sol", "low"),
            validation_config=episode.config,
            criterion_policy=current.CURRENT_POLICY,
            advisory_horizon={"target_close": "2026-11-05T07:00:00Z"},
            observation_evidence=observed,
        )
        return receipt.request_sha256, seen[0]

    original, _ = requested()
    facts["research_bars"][0]["volume"] = "11"
    changed, request = requested()
    assert original != changed
    import json

    assert json.loads(request["input"])["observation_evidence"]["rows"][0][5] == "11"


def test_both_treatments_swap_controls_then_apply_their_own_stop_and_same_sample_costs():
    from test_mvp_r_005_correction_v3_contracts import _raw_three_fold_packet, _typed_hypothesis, _validation_config
    from test_mvp_r_003_contracts import plan
    from futures_agent_os.research_experiment.mvp_r_005.treatment_view import build_treatment_metric_view
    from futures_agent_os.research_experiment.mvp_r_003.contracts import HypothesisFamily

    config = _validation_config()
    views = {}
    for direction in ("FOLLOW", "INVERT"):
        hypothesis = replace(
            _typed_hypothesis(),
            parameters=(("direction", direction), ("threshold", "0.010")),
            family=HypothesisFamily.MOMENTUM_CONTINUATION if direction == "FOLLOW" else HypothesisFamily.MEAN_REVERSION,
        )
        compiled = replace(
            plan(),
            hypothesis_ref=hypothesis.identity,
            primary_metric="signal_accuracy",
            config_ref="validation-config://" + config.content_sha256,
        )
        raw = _raw_three_fold_packet(compiled.identity)
        # A sustained contrarian-favouring synthetic scenario; no real tools or market claim.
        runs = []
        for run in raw.tool_runs:
            metrics = dict(run.metrics)
            if run.tool == "walk_forward_test":
                metrics.update(
                    fold_3_signal_accuracy="0.4",
                    fold_3_counterfactual_signal_accuracy="0.6",
                    fold_3_proxy_net_return="-0.03",
                    fold_3_counterfactual_net_return="0.025",
                )
            runs.append(replace(run, metrics=tuple(sorted(metrics.items()))))
        raw = replace(raw, tool_runs=tuple(runs))
        view = build_treatment_metric_view(raw, hypothesis=hypothesis, plan=compiled, config=config)
        views[direction] = (view, current.stopped_policy_decision(view, config))
    follow, follow_decision = views["FOLLOW"]
    invert, invert_decision = views["INVERT"]
    assert follow.fold_count == 2 and invert.fold_count == 3
    assert follow_decision["policy_verdict"] == "REJECT"
    assert invert_decision["policy_verdict"] == "ACCEPT"
    assert Decimal(invert.metric_map["fold_1_proxy_net_return"]) == Decimal("0.008")
    assert Decimal(invert.metric_map["fold_1_counterfactual_net_return"]) == Decimal("-0.010")
    assert (
        Decimal(invert_decision["stopped_oos_metrics"]["stressed_net_return"])
        == Decimal("0.048") - Decimal("0.0003") * 15
    )
    assert (
        Decimal(invert_decision["stopped_oos_metrics"]["control_stressed_net_return"])
        == Decimal("-0.06") - Decimal("0.0003") * 15
    )
    assert follow_decision["oos_signal_count"] == 10 and invert_decision["oos_signal_count"] == 15


def test_direction_family_compiler_constraints_are_declared_before_current_request(source):
    dataset = source[0]()
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=backend.governed.frozen._validation_config(),
        cost_assumption_ref="cost:scenario",
        rule_ref="rule:actual",
    )
    seen = []
    work = proposal_runner.SupportedNativeWorkloads(
        native_transport({"status": "DECLINE_NO_SUPPORTED_HYPOTHESIS", "reason": "Fixture", "hypotheses": []}, seen)
    )
    work.generate_hypotheses(
        episode.contract,
        proposal_runner.StructuredModelConfig("gpt-6.1-sol", "low"),
        validation_config=episode.config,
        criterion_policy=current.CURRENT_POLICY,
        advisory_horizon={"target_close": "2026-11-05T07:00:00Z"},
        observation_evidence=current.current_observation_evidence(episode),
    )
    import json

    policy = json.loads(seen[0]["input"])["compiler_policy"]
    assert policy["supported_constraints"]["direction"] == ["FOLLOW", "INVERT"]
    assert policy["criterion_policy"].endswith("/v2")
    assert policy["family_direction_mapping"] == {"FOLLOW": "MOMENTUM_CONTINUATION", "INVERT": "MEAN_REVERSION"}
    assert "allOf" not in seen[0]["output_schema"]["properties"]["hypotheses"]["items"]


@pytest.mark.parametrize("instrument,symbol", [("DCE.P2701", "DCE.p2701"), ("SHFE.AU2702", "SHFE.au2702")])
def test_current_daily_nonpilot_instrument_flows_through_authority_observation_and_registration(
    source, instrument, symbol
):
    from futures_agent_os.adapters.arch008_current_context import freeze_current_registration

    dataset = source[0](instrument)
    assert dataset.dataset.manifest.instrument_universe == (instrument,)
    assert dataset.dataset.manifest.provenance.source_uri == "tqsdk://kline/" + symbol
    assert all(row.values["instrument_id"] == instrument for row in dataset.records)
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=backend.governed.frozen._validation_config(),
        cost_assumption_ref="cost:configured-scenario",
        rule_ref="rule:configured-contract",
        advisory_horizon={
            "last_completed_close": dataset.records[-1].event_time.to_dict()["recorded_at"],
            "target_close": "2026-11-05T07:00:00Z",
        },
    )
    assert episode.contract.instrument == episode.view.instrument_id == instrument
    assert current.current_observation_evidence(episode)["provenance"]["instrument"] == instrument
    hypothesis = replace(
        synthetic_hypothesis("nonpilot-fixture"),
        market_condition=episode.contract.market_state,
        parameters=(("direction", "FOLLOW"), ("threshold", format(episode.config.signal_threshold, "f"))),
        primary_metric="signal_accuracy",
        cost_assumption_ref=episode.contract.cost_ref.uri,
        supporting_evidence_refs=(episode.contract.market_snapshot_ref.uri,),
        strongest_counter_evidence_refs=(episode.contract.feature_ref.uri,),
    )
    stage = {
        "strategy_ref": "grok-bot-discretionary-v1",
        "strategy_version": "grok-bot-discretionary-v1",
        "decision_scope": "explicit-nonpilot-simulation",
        "derived_manifest_sha256": dataset_manifest_sha256(dataset.dataset.manifest),
    }
    binding, registration, prepared = freeze_current_registration(
        episode, hypothesis, stage, Path("synthetic-stage.json"), "d" * 64
    )
    assert binding["scope"]["instrument"] == registration["instrument"] == prepared["research_instrument"] == instrument
    assert prepared["tradable"] is False and prepared["promotion_allowed"] is False
    # An otherwise real authorized record cannot be projected under another contract.
    bad = replace(episode.records[-1], values={**episode.records[-1].values, "instrument_id": "SHFE.AG2612"})
    with pytest.raises(ValueError, match="FUTURE_OR_SCOPE_MISMATCH"):
        current.current_observation_evidence(replace(episode, records=(*episode.records[:-1], bad)))


def test_current_authorized_manifest_cannot_relabel_another_contract_source_uri(source):
    dataset = source[0]("DCE.P2701")
    wrong_provenance = replace(dataset.dataset.manifest.provenance, source_uri="tqsdk://kline/SHFE.ag2612")
    wrong_manifest = replace(dataset.dataset.manifest, provenance=wrong_provenance)
    relabelled = replace(dataset, dataset=replace(dataset.dataset, manifest=wrong_manifest))
    with pytest.raises(ValueError, match="non-synthetic external source URI"):
        current.issue_current_daily_episode(
            relabelled,
            authority=authority_for(relabelled),
            provider_contract_sha256="c" * 64,
            config=backend.governed.frozen._validation_config(),
            cost_assumption_ref="cost:configured",
            rule_ref="rule:configured",
        )
