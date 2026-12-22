"""Bounded, deterministic assessment of a linked GROK-006 research experiment."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast

from futures_agent_os.research_experiment.mvp_r_003 import (
    ExecutableExperimentPlan,
    ExperimentResultPacket,
    HypothesisSpec,
    ResearchFinalVerdict,
    ToolRunResult,
)

from futures_agent_os.shared_kernel import canonical_sha256

from .lesson_validation import LessonValidation, LessonValidationService
from .memory_curator import LessonCandidate

_REQUIRED_TOOLS = frozenset(
    {"l0_signal_test", "l1_bar_backtest", "walk_forward_test", "cost_slippage_stress", "counterfactual_test"}
)


def _freeze(value: object) -> object:
    if value is None or type(value) in {str, int, bool}:
        return value
    if type(value) in {list, tuple}:
        return tuple(_freeze(item) for item in cast(list[object] | tuple[object, ...], value))
    if type(value) is dict:
        return {key: _freeze(item) for key, item in value.items()}
    raise ValueError("experiment artifact contains unsupported value")


def hydrate_experiment(
    payload: dict[str, Any],
) -> tuple[HypothesisSpec, ExecutableExperimentPlan, ExperimentResultPacket, ResearchFinalVerdict]:
    """Verify the outer digest and every typed, content-addressed research contract."""
    core = {key: value for key, value in payload.items() if key not in {"content_sha256", "recorded_at"}}
    if canonical_sha256(cast(Any, _freeze(core))) != payload.get("content_sha256"):
        raise ValueError("experiment artifact digest mismatch")
    if payload.get("tradable") is not False or payload.get("promotion_allowed") is not False:
        raise ValueError("research experiment cannot carry trading or promotion authority")
    try:
        hypothesis = HypothesisSpec.hydrate(payload["hypothesis"])
        plan = ExecutableExperimentPlan.hydrate(payload["plan"])
        result = ExperimentResultPacket.hydrate(payload["result"])
        verdict = ResearchFinalVerdict.hydrate(payload["verdict"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"experiment artifact contract mismatch: {exc}") from exc
    if (
        len(plan.tool_requests) != len(_REQUIRED_TOOLS)
        or len(result.tool_runs) != len(_REQUIRED_TOOLS)
        or {run.tool for run in result.tool_runs} != _REQUIRED_TOOLS
    ):
        raise ValueError("experiment requires exactly one request and run for each declared tool")
    validation_binding(payload)
    if str(payload.get("criterion_policy", "")).startswith("arch008-daily-treatment-stopped-comparisons/"):
        from futures_agent_os.research_experiment.mvp_r_005.treatment_view import build_treatment_metric_view
        from futures_agent_os.research_experiment.current_ag_daily import stopped_policy_decision
        from futures_agent_os.research_experiment.validation_tools import ValidationConfig

        config = ValidationConfig.hydrate(payload["validation_config_value"])
        view = build_treatment_metric_view(result, hypothesis=hypothesis, plan=plan, config=config)
        if _freeze(payload.get("treatment_metric_view")) != _freeze(view.to_dict()):
            raise ValueError("current stopped treatment view differs from raw packet")
        decision = stopped_policy_decision(view, config)
        if verdict.verdict.value != decision["policy_verdict"]:
            raise ValueError("current policy verdict differs from retained-fold comparisons")
    return hypothesis, plan, result, verdict


def registered_baseline_ref(payload: dict[str, Any]) -> str:
    """Identity of the research-only baseline represented by this sealed experiment."""
    hypothesis, plan, _, _ = hydrate_experiment(payload)
    digest = canonical_sha256(
        {
            "schema": "grok-learning-research-baseline.v1",
            "experiment_sha256": payload["content_sha256"],
            "hypothesis_ref": hypothesis.identity,
            "plan_ref": plan.identity,
            "instrument": payload["instrument"],
            "dataset_manifest_sha256": payload["dataset_manifest_sha256"],
            "source_code_ref": payload["source_code_ref"],
        }
    )
    return f"strategy-version://{digest}"


def validation_binding(payload: dict[str, object]) -> dict[str, str]:
    """Exact predeclared hypothesis, data, and executable plan identity."""
    try:
        parts = tuple(payload[key] for key in ("hypothesis", "plan", "result", "verdict"))
        if not all(isinstance(item, dict) for item in parts):
            raise ValueError("experiment artifact has incomplete hypothesis lineage")
        hypothesis, plan, result, verdict = (cast(dict[str, Any], item) for item in parts)
        hypothesis_ref = (
            f"hypothesis://{hypothesis['hypothesis_id']}/v{hypothesis['version']}/{hypothesis['content_sha256']}"
        )
        plan_ref = f"experiment-plan://{plan['plan_id']}/{plan['content_sha256']}"
        result_ref = f"experiment-result://{result['packet_id']}/{result['content_sha256']}"
        refs = verdict["result_refs"]
        if (
            plan["hypothesis_ref"] != hypothesis_ref
            or plan["dataset_ref"] != f"dataset://{payload['dataset_manifest_sha256']}"
            or plan["primary_metric"] != hypothesis["primary_metric"]
            or plan["code_ref"] != payload["source_code_ref"]
            or result["plan_ref"] != plan_ref
            or verdict["hypothesis_ref"] != hypothesis_ref
            or not isinstance(refs, (tuple, list))
            or tuple(refs) != (result_ref,)
        ):
            raise ValueError("experiment artifact has inconsistent hypothesis lineage")
        return {
            "schema": "grok-learning-validation-binding.v1",
            "research_episode_id": str(payload["research_episode_id"]),
            "dataset_manifest_sha256": str(payload["dataset_manifest_sha256"]),
            "hypothesis_ref": hypothesis_ref,
            "hypothesis_sha256": str(hypothesis["content_sha256"]),
            "plan_ref": plan_ref,
            "primary_metric": str(hypothesis["primary_metric"]),
            "cost_assumption_ref": str(hypothesis["cost_assumption_ref"]),
        }
    except (KeyError, TypeError) as exc:
        raise ValueError("experiment artifact has incomplete hypothesis lineage") from exc


@dataclass(frozen=True, slots=True)
class CandidateAssessment:
    verdict: str
    reason_codes: tuple[str, ...]
    validation: LessonValidation
    source_refs: tuple[str, ...]


def _metric(run: ToolRunResult, key: str, *, bounded: bool = False) -> Decimal | None:
    values = dict(run.metrics)
    if values.get(f"{key}_unit") != "ratio" or key not in values:
        return None
    try:
        number = Decimal(values[key])
    except InvalidOperation, TypeError, ValueError:
        return None
    if not number.is_finite() or (bounded and not 0 <= number <= 1):
        return None
    return number


def assess_linked_experiment(
    candidate: LessonCandidate, payload: dict[str, Any], experiment_sha256: str, now: datetime
) -> CandidateAssessment:
    hypothesis, _, result, typed_verdict = hydrate_experiment(payload)
    try:
        declared = json.loads(candidate.validation_plan)
    except (TypeError, ValueError) as exc:
        raise ValueError("candidate lacks an explicit validation binding") from exc
    if declared != validation_binding(payload):
        raise ValueError("candidate validation binding differs from linked experiment")
    if experiment_sha256 != payload.get("content_sha256"):
        raise ValueError("linked experiment digest differs from stored payload")
    tools = {run.tool: run for run in result.tool_runs}
    reasons: list[str] = []
    if dict(hypothesis.parameters).get("direction") != "FOLLOW":
        reasons.append("UNSUPPORTED_TREATMENT_DIRECTION")
    if not result.complete or any(run.status != "SUCCESS" for run in result.tool_runs):
        reasons.append("INCOMPLETE_RESEARCH_TOOLS")
    oos = _metric(tools["walk_forward_test"], "positive_fold_ratio", bounded=True)
    stressed = _metric(tools["cost_slippage_stress"], "stressed_net_return")
    walk_metrics = dict(tools["walk_forward_test"].metrics)
    drawdown = (
        _metric(tools["walk_forward_test"], "oos_daily_close_proxy_max_drawdown_ratio", bounded=True)
        if walk_metrics.get("oos_daily_close_proxy_max_drawdown_method") == "additive_oos_daily_close_net_return.v1"
        else None
    )
    if oos is None:
        reasons.append("OOS_METRIC_MISSING")
    elif oos < Decimal("0.5"):
        reasons.append("OOS_BELOW_MINIMUM")
    if stressed is None:
        reasons.append("COST_METRIC_MISSING")
    elif stressed <= 0:
        reasons.append("COST_STRESS_FAILED")
    if drawdown is None:
        reasons.append("DRAWDOWN_METRIC_MISSING")
    elif drawdown > Decimal("0.2"):
        reasons.append("DRAWDOWN_LIMIT_FAILED")
    if typed_verdict.verdict.value == "REJECT":
        reasons.append("EXPERIMENT_REJECTED")
    failure = any(
        code in reasons
        for code in ("OOS_BELOW_MINIMUM", "COST_STRESS_FAILED", "DRAWDOWN_LIMIT_FAILED", "EXPERIMENT_REJECTED")
    )
    verdict = "REJECT" if failure else "PASS" if not reasons and typed_verdict.verdict.value == "ACCEPT" else "DEFER"
    if str(payload.get("criterion_policy", "")).startswith("arch008-daily-treatment-stopped-comparisons/"):
        # Retrospective comparison evidence is not independent lesson evidence.
        # A scoped negative remains usable; ACCEPT never silently qualifies a
        # lesson through legacy raw/full-window thresholds.
        verdict = "REJECT" if typed_verdict.verdict.value == "REJECT" else "DEFER"
        reasons = ["CURRENT_RETROSPECTIVE_COMPARISON_NOT_LESSON_QUALIFICATION"]
        if verdict == "REJECT":
            reasons.append("EXPERIMENT_REJECTED")
    if verdict == "DEFER" and not reasons:
        reasons.append("EXPERIMENT_NOT_ACCEPTED")
    source_refs = tuple(
        dict.fromkeys(
            [f"experiment:{experiment_sha256}"]
            + [str(ref) for name in sorted(_REQUIRED_TOOLS) for ref in tools[name].source_refs]
        )
    )[:32]
    validation_id = canonical_sha256(
        {"candidate": candidate.content_sha256, "experiment": experiment_sha256, "policy": "grok-lesson-validation.v1"}
    )
    validation = LessonValidationService().assess(
        candidate,
        f"lesson-validation:{validation_id}",
        source_refs,
        verdict == "PASS",
        ",".join(reasons) or "ALL_GATES_PASSED",
        now,
    )
    return CandidateAssessment(verdict, tuple(reasons), validation, source_refs)


__all__ = [
    "CandidateAssessment",
    "assess_linked_experiment",
    "hydrate_experiment",
    "registered_baseline_ref",
    "validation_binding",
]
