#!/usr/bin/env python3
"""Test the registered AG FOLLOW hypothesis in a governed NOISE research episode."""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Any

from futures_agent_os.research_experiment.mvp_r_003 import HypothesisSpec, MvpR003ExperimentAdapter
from futures_agent_os.research_experiment.mvp_r_003.hypothesis_validator import HypothesisValidator
from futures_agent_os.shared_kernel import canonical_sha256

import run_grok_learning_experiment as governed


ROOT = Path(__file__).resolve().parents[1]
PARENT_EVIDENCE = ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json"
_TOOLS = (
    "l0_signal_test",
    "l1_bar_backtest",
    "walk_forward_test",
    "cost_slippage_stress",
    "counterfactual_test",
)


def source_code_ref() -> str:
    digest = hashlib.sha256()
    digest.update(governed.code_ref().encode())
    for relative in (
        "scripts/run_grok_follow_noise_experiment.py",
        "src/futures_agent_os/research_experiment/mvp_r_003/hypothesis_validator.py",
        "src/futures_agent_os/research_experiment/mvp_r_003/contracts.py",
    ):
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update((ROOT / relative).read_bytes())
    return f"source-sha256:{digest.hexdigest()}"


def published_parent_digest(parent: HypothesisSpec) -> str:
    published = json.loads(PARENT_EVIDENCE.read_text(encoding="utf-8"))
    if published.get("research_episode_id") != "r003-ag-uptrend":
        raise ValueError("published parent belongs to another research episode")
    saved = HypothesisSpec.hydrate(published["hypothesis"])
    if saved != parent:
        raise ValueError("the FOLLOW parent differs from its published research hypothesis")
    return str(published["content_sha256"])


def require_complete_result(result: Any) -> None:
    if not result.complete or tuple((run.tool, run.status) for run in result.tool_runs) != tuple(
        (tool, "SUCCESS") for tool in _TOOLS
    ):
        raise ValueError("the governed five-tool experiment did not complete successfully")


def prepare():
    original, _, original_config = governed._issue_shfe_episode("r003-ag-uptrend")
    selected, authority, config = governed._issue_shfe_episode("r003-ag-noise")
    parent = governed.frozen._template_hypothesis(original.contract, original_config)
    parent_experiment_sha256 = published_parent_digest(parent)
    default_noise = governed.frozen._template_hypothesis(selected.contract, config)
    if dict(parent.parameters)["direction"] != "FOLLOW" or dict(default_noise.parameters)["direction"] != "INVERT":
        raise ValueError("registered hypothesis templates changed before the frozen transfer test")
    hypothesis = replace(
        parent,
        hypothesis_id="r003-ag-noise-follow-uptrend",
        market_condition=selected.contract.market_state,
        supporting_evidence_refs=(selected.contract.feature_ref.uri,),
        strongest_counter_evidence_refs=(selected.contract.market_snapshot_ref.uri,),
        cost_assumption_ref=selected.contract.cost_ref.uri,
        unknowns=selected.contract.unknowns,
        parent_hypothesis_ref=parent.identity,
    )
    validation = HypothesisValidator().validate(selected.contract, hypothesis)
    if validation.status.value != "EXECUTABLE":
        raise ValueError(f"noise-context FOLLOW hypothesis is not executable: {validation.reason_codes}")
    plan = MvpR003ExperimentAdapter().instantiate(selected.contract, hypothesis, config, code_ref=source_code_ref())
    if plan.hypothesis_ref != hypothesis.identity or plan.code_ref != source_code_ref():
        raise ValueError("the plan does not bind the frozen hypothesis and wrapper code")
    if plan.tool_requests != _TOOLS:
        raise ValueError("the governed experiment tool suite changed")
    freeze: dict[str, Any] = {
        "schema": "grok-006.follow-noise-freeze.v1",
        "research_episode_id": selected.contract.episode_id,
        "instrument": selected.contract.instrument,
        "market_condition": selected.contract.market_state,
        "market_cutoff": selected.contract.market_cutoff,
        "acquired_at": selected.contract.acquired_at,
        "dataset_manifest_sha256": selected.contract.dataset_ref.content_sha256,
        "record_count": len(selected.records),
        "parent_hypothesis": parent.to_dict(),
        "parent_experiment_sha256": parent_experiment_sha256,
        "noise_default_hypothesis_ref": default_noise.identity,
        "hypothesis": hypothesis.to_dict(),
        "hypothesis_validation": validation.to_dict(),
        "plan": plan.to_dict(),
        "cost_assumption_ref": hypothesis.cost_assumption_ref,
        "config_ref": plan.config_ref,
        "source_code_ref": plan.code_ref,
        "derivation_reason": (
            "Test the registered UP_TREND FOLLOW operator, threshold and metric in the NOISE episode. "
            "Rebind market condition, evidence and cost to that point-in-time episode; "
            "give the derived hypothesis a separate identity. The default NOISE template is INVERT and is not run."
        ),
        "boundary": "Official Q2 daily-bar retrospective research only; no intraday stop or trading validation",
    }
    return selected, authority, config, hypothesis, plan, freeze


def _write_once(path: Path, payload: dict[str, Any]) -> None:
    normalized = json.loads(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != normalized:
            raise ValueError(f"frozen artifact differs from existing file: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("freeze", "execute"), required=True)
    parser.add_argument("--freeze-output", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--execution-log", type=Path)
    parser.add_argument("--database-url")
    args = parser.parse_args()
    selected, authority, config, hypothesis, plan, freeze = prepare()
    if args.phase == "freeze":
        _write_once(args.freeze_output, freeze)
        print(
            json.dumps(
                {
                    "phase": "FROZEN",
                    "path": str(args.freeze_output),
                    "episode": freeze["research_episode_id"],
                    "dataset_sha256": freeze["dataset_manifest_sha256"],
                    "hypothesis_sha256": hypothesis.content_sha256,
                    "plan_sha256": plan.content_sha256,
                    "source_code_ref": plan.code_ref,
                },
                sort_keys=True,
            )
        )
        return
    if args.output is None or args.execution_log is None or not args.database_url:
        raise ValueError("execution requires artifact, log and explicitly selected database paths")
    if not args.freeze_output.exists() or json.loads(args.freeze_output.read_text(encoding="utf-8")) != json.loads(
        json.dumps(freeze, ensure_ascii=False, sort_keys=True)
    ):
        raise ValueError("freeze differs from current governed data, hypothesis, plan or code")
    result = MvpR003ExperimentAdapter().execute_replay(
        plan=plan,
        episode=selected.view,
        window=selected.window,
        records=selected.records,
        market_state=selected.stratum,
        config=config,
        result_authority=authority,
        hypothesis=hypothesis,
    )
    require_complete_result(result)
    verdict = governed.frozen._deterministic_verdict(hypothesis, result)
    payload: dict[str, Any] = {
        "schema": "grok-learning-experiment.v1",
        "research_episode_id": selected.contract.episode_id,
        "instrument": selected.contract.instrument,
        "source": "SHFE official daily futures archive",
        "mode": "RETROSPECTIVE_SEALED_REPLAY",
        "tradable": False,
        "dataset_manifest_sha256": selected.contract.dataset_ref.content_sha256,
        "record_count": len(selected.records),
        "market_cutoff": selected.contract.market_cutoff,
        "acquired_at": selected.contract.acquired_at,
        "source_code_ref": plan.code_ref,
        "hypothesis": hypothesis.to_dict(),
        "plan": plan.to_dict(),
        "result": result.to_dict(),
        "verdict": verdict.to_dict(),
        "hypothesis_derivation": {
            "parent_hypothesis_ref": hypothesis.parent_hypothesis_ref,
            "default_noise_hypothesis_ref": freeze["noise_default_hypothesis_ref"],
            "reason": freeze["derivation_reason"],
        },
        "promotion_allowed": False,
    }
    payload["content_sha256"] = canonical_sha256(payload)
    recorded_at = datetime.now(UTC).isoformat()
    if args.output.exists():
        old = json.loads(args.output.read_text(encoding="utf-8"))
        if old.get("content_sha256") != payload["content_sha256"]:
            raise ValueError("existing experiment artifact differs from current frozen experiment")
        recorded_at = old["recorded_at"]
    payload["recorded_at"] = recorded_at
    _write_once(args.output, payload)
    governed.persist(payload, args.database_url, None)
    _write_once(
        args.execution_log,
        {
            "schema": "grok-006.follow-noise-execution-log.v1",
            "research_episode_id": selected.contract.episode_id,
            "hypothesis_ref": hypothesis.identity,
            "plan_ref": plan.identity,
            "dataset_manifest_sha256": selected.contract.dataset_ref.content_sha256,
            "source_code_ref": plan.code_ref,
            "result_ref": result.identity,
            "steps": [
                {"tool": run.tool, "status": run.status, "source_refs": list(run.source_refs)}
                for run in result.tool_runs
            ],
            "complete": result.complete,
            "verdict": verdict.verdict.value,
            "persisted_experiment_sha256": payload["content_sha256"],
            "candidate_id": None,
            "research_only": True,
        },
    )
    print(
        json.dumps(
            {
                "phase": "PERSISTED",
                "output": str(args.output),
                "content_sha256": payload["content_sha256"],
                "complete": result.complete,
                "tool_statuses": [run.status for run in result.tool_runs],
                "verdict": verdict.verdict.value,
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
