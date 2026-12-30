"""Bound research validation cannot turn missing evidence into an active lesson."""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from futures_agent_os.learning_review.grok_candidate_validation import assess_linked_experiment, validation_binding
from futures_agent_os.learning_review.memory_curator import LessonCandidate
from futures_agent_os.learning_review.post_trade_reviewer import Reflection
from futures_agent_os.research_experiment.mvp_r_003 import (
    ExecutableExperimentPlan,
    ExperimentResultPacket,
    FinalVerdict,
    HypothesisSpec,
    ResearchFinalVerdict,
)
from futures_agent_os.research_experiment.mvp_replay import _oos_daily_close_proxy_max_drawdown
from futures_agent_os.research_experiment.walk_forward import OosFoldEvaluation, WalkForwardFoldWindow
from futures_agent_os.shared_kernel import canonical_sha256

ROOT = Path(__file__).resolve().parents[2]
_DRAWDOWN = "oos_daily_close_proxy_max_drawdown_ratio"
_METHOD = "oos_daily_close_proxy_max_drawdown_method"


def _artifact():
    return json.loads((ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text())


def _candidate(artifact):
    return LessonCandidate(
        "lesson_candidate_test",
        Reflection(
            "trade_episode_test",
            "Observed a simulated exit",
            None,
            ("decision:test", "execution:test", "accounting:test"),
        ),
        ("Out of sample evidence",),
        (artifact["instrument"],),
        Decimal("0.4"),
        "30 days",
        json.dumps(validation_binding(artifact), sort_keys=True),
    )


def _freeze(value):
    if isinstance(value, dict):
        return {key: _freeze(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    return value


def _walk_metrics(artifact, *, drawdown=None, unit="ratio", method="additive_oos_daily_close_net_return.v1"):
    run = next(item for item in artifact["result"]["tool_runs"] if item["tool"] == "walk_forward_test")
    metrics = dict(run["metrics"])
    metrics["positive_fold_ratio"] = "0.8"
    for key in (_DRAWDOWN, f"{_DRAWDOWN}_unit", _METHOD):
        metrics.pop(key, None)
    if drawdown is not None:
        metrics.update({_DRAWDOWN: drawdown, f"{_DRAWDOWN}_unit": unit, _METHOD: method})
    return tuple(sorted(metrics.items()))


def _replace_contracts(
    artifact, *, walk_metrics=None, stress_metrics=None, accepted=False, duplicate=False, direction=None
):
    artifact = copy.deepcopy(artifact)
    hypothesis = HypothesisSpec.hydrate(artifact["hypothesis"])
    if direction is not None:
        hypothesis = replace(
            hypothesis,
            parameters=tuple((key, direction if key == "direction" else value) for key, value in hypothesis.parameters),
        )
    plan = ExecutableExperimentPlan.hydrate(artifact["plan"])
    if direction is not None:
        plan = replace(plan, hypothesis_ref=hypothesis.identity)
    result = ExperimentResultPacket.hydrate(artifact["result"])
    runs = list(result.tool_runs)
    for index, run in enumerate(runs):
        if run.tool == "walk_forward_test" and walk_metrics is not None:
            runs[index] = replace(run, metrics=tuple(walk_metrics))
        if run.tool == "cost_slippage_stress" and stress_metrics is not None:
            runs[index] = replace(run, metrics=tuple(stress_metrics))
    if duplicate:
        runs.append(runs[0])
    result = replace(result, plan_ref=plan.identity, tool_runs=tuple(runs))
    verdict = ResearchFinalVerdict.hydrate(artifact["verdict"])
    verdict = replace(
        verdict,
        verdict=FinalVerdict.ACCEPT if accepted else verdict.verdict,
        hypothesis_ref=hypothesis.identity,
        result_refs=(result.identity,),
    )
    artifact["hypothesis"] = hypothesis.to_dict()
    artifact["plan"] = plan.to_dict()
    artifact["result"] = result.to_dict()
    artifact["verdict"] = verdict.to_dict()
    artifact["content_sha256"] = canonical_sha256(
        _freeze({key: value for key, value in artifact.items() if key not in {"content_sha256", "recorded_at"}})
    )
    return artifact


def test_rejected_experiment_records_failed_validation_without_activation():
    artifact = _artifact()
    assessment = assess_linked_experiment(
        _candidate(artifact), artifact, artifact["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert assessment.verdict == "REJECT"
    assert assessment.validation.passed is False
    assert "OOS_BELOW_MINIMUM" in assessment.reason_codes
    assert f"experiment:{artifact['content_sha256']}" in assessment.source_refs


def test_acceptance_requires_oos_cost_and_drawdown_metrics():
    artifact = _artifact()
    candidate = _candidate(artifact)
    metrics = _walk_metrics(artifact)
    artifact = _replace_contracts(artifact, walk_metrics=metrics, accepted=True)
    deferred = assess_linked_experiment(
        candidate, artifact, artifact["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert deferred.verdict == "DEFER"
    assert deferred.reason_codes == ("DRAWDOWN_METRIC_MISSING",)
    artifact = _replace_contracts(
        _artifact(),
        walk_metrics=_walk_metrics(_artifact(), drawdown="0.1"),
        accepted=True,
    )
    passed = assess_linked_experiment(
        candidate, artifact, artifact["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert passed.verdict == "PASS"
    assert passed.validation.passed is True
    artifact = _replace_contracts(
        _artifact(),
        walk_metrics=_walk_metrics(_artifact(), drawdown="0.3"),
        accepted=True,
    )
    rejected = assess_linked_experiment(
        candidate, artifact, artifact["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert rejected.verdict == "REJECT"
    assert "DRAWDOWN_LIMIT_FAILED" in rejected.reason_codes


def test_candidate_plan_must_match_linked_hypothesis():
    artifact = _artifact()
    candidate = _candidate(artifact)
    altered = copy.deepcopy(artifact)
    altered["research_episode_id"] = "unrelated-research-episode"
    with pytest.raises(ValueError, match="digest mismatch"):
        assess_linked_experiment(candidate, altered, altered["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC))


@pytest.mark.parametrize(
    "contract,key,value",
    [
        ("hypothesis", "primary_metric", "tampered"),
        ("plan", "primary_metric", "tampered"),
        ("result", "packet_id", "tampered"),
        ("verdict", "rationale", "tampered"),
    ],
)
def test_stale_nested_hash_cannot_pass(contract, key, value):
    artifact = _artifact()
    candidate = _candidate(artifact)
    stale = copy.deepcopy(artifact)
    stale[contract][key] = value
    stale["content_sha256"] = canonical_sha256(
        _freeze({key: value for key, value in stale.items() if key not in {"content_sha256", "recorded_at"}})
    )
    with pytest.raises(ValueError, match="contract mismatch"):
        assess_linked_experiment(candidate, stale, stale["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC))


def test_top_level_authority_flags_cannot_pass():
    artifact = _artifact()
    candidate = _candidate(artifact)
    artifact["promotion_allowed"] = True
    artifact["content_sha256"] = canonical_sha256(
        _freeze({key: value for key, value in artifact.items() if key not in {"content_sha256", "recorded_at"}})
    )
    with pytest.raises(ValueError, match="promotion authority"):
        assess_linked_experiment(candidate, artifact, artifact["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC))


def test_duplicate_tool_runs_or_plan_requests_cannot_pass():
    artifact = _artifact()
    candidate = _candidate(artifact)
    duplicate = _replace_contracts(artifact, duplicate=True)
    with pytest.raises(ValueError, match="exactly one request and run"):
        assess_linked_experiment(candidate, duplicate, duplicate["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC))
    duplicated_plan = copy.deepcopy(artifact["plan"])
    duplicated_plan["tool_requests"].append(duplicated_plan["tool_requests"][0])
    duplicated_plan["content_sha256"] = canonical_sha256(
        _freeze(
            {key: value for key, value in duplicated_plan.items() if key not in {"schema_version", "content_sha256"}}
        )
    )
    with pytest.raises(ValueError, match="cannot contain duplicates"):
        ExecutableExperimentPlan.hydrate(duplicated_plan)


@pytest.mark.parametrize(
    "metric,unit,value",
    [
        ("positive_fold_ratio", "percent", "0.8"),
        ("positive_fold_ratio", "ratio", "1.2"),
        (_DRAWDOWN, "percent", "0.1"),
        (_DRAWDOWN, "ratio", "-0.1"),
    ],
)
def test_invalid_metric_units_or_ratio_domains_cannot_pass(metric, unit, value):
    artifact = _artifact()
    candidate = _candidate(artifact)
    metrics = dict(_walk_metrics(artifact, drawdown="0.1"))
    metrics[metric] = value
    metrics[f"{metric}_unit"] = unit
    prepared = _replace_contracts(artifact, walk_metrics=metrics.items(), accepted=True)
    assessment = assess_linked_experiment(
        candidate, prepared, prepared["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert assessment.verdict != "PASS"


def test_cost_metric_requires_ratio_unit():
    artifact = _artifact()
    candidate = _candidate(artifact)
    stress = next(run for run in artifact["result"]["tool_runs"] if run["tool"] == "cost_slippage_stress")
    prepared = _replace_contracts(
        artifact,
        walk_metrics=_walk_metrics(artifact, drawdown="0.1"),
        stress_metrics=[
            (name, "percent" if name == "stressed_net_return_unit" else value) for name, value in stress["metrics"]
        ],
        accepted=True,
    )
    assessment = assess_linked_experiment(
        candidate, prepared, prepared["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert assessment.verdict == "DEFER"
    assert "COST_METRIC_MISSING" in assessment.reason_codes


def test_drawdown_method_must_name_the_daily_close_proxy():
    artifact = _artifact()
    candidate = _candidate(artifact)
    prepared = _replace_contracts(
        artifact,
        walk_metrics=_walk_metrics(artifact, drawdown="0.1", method="intraday_equity_drawdown.v1"),
        accepted=True,
    )
    assessment = assess_linked_experiment(
        candidate, prepared, prepared["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert assessment.verdict == "DEFER"
    assert assessment.reason_codes == ("DRAWDOWN_METRIC_MISSING",)


def test_inverse_hypothesis_cannot_pass_with_follow_only_raw_metrics():
    artifact = _artifact()
    prepared = _replace_contracts(
        artifact, walk_metrics=_walk_metrics(artifact, drawdown="0.1"), accepted=True, direction="INVERT"
    )
    candidate = _candidate(prepared)
    assessment = assess_linked_experiment(
        candidate, prepared, prepared["content_sha256"], datetime(2026, 9, 24, tzinfo=UTC)
    )
    assert assessment.verdict == "DEFER"
    assert assessment.reason_codes == ("UNSUPPORTED_TREATMENT_DIRECTION",)


def test_replay_drawdown_uses_chronological_oos_daily_close_path_only():
    def fold(index, train_start, test_start, test_end, signal_count):
        window = WalkForwardFoldWindow(
            index, train_start, train_start + 1, train_start + 1, test_start, test_start, test_end
        )
        return OosFoldEvaluation(
            window,
            signal_count,
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            "2026-01-01T00:00:00Z",
            "2026-01-02T00:00:00Z",
            "2026-01-03T00:00:00Z",
            "2026-01-04T00:00:00Z",
            "a" * 64,
            1,
        )

    folds = (fold(1, 0, 2, 4, 2), fold(2, 2, 4, 6, 1))
    # First two values are train/embargo; the final extreme loss is after the OOS cutoff.
    signals = (1, 1, 1, -1, 1, 0, 1)
    returns = (Decimal(0), Decimal(0), Decimal("-0.1"), Decimal("0.2"), Decimal("0.05"), Decimal(0), Decimal("-0.9"))
    assert _oos_daily_close_proxy_max_drawdown(folds, signals, returns, Decimal("0.01")) == Decimal("0.32")
