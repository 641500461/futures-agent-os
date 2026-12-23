"""Run the approved SHFE-only research lane.

This entry point deliberately reuses the already qualified MVP-R-005 research
composition while narrowing its data authority to the active SHFE AG/CU
manifest.  It never loads CZCE data and never creates trading facts.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from uuid import uuid4
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import run_mvp_r_005 as runner

from futures_agent_os.adapters import OfficialCodexAppServerTransport
from futures_agent_os.reference_market_data import DatasetLayer, LocalFileDataStore
from futures_agent_os.research_experiment.mvp_r_005 import MvpR005ModelWorkloads, assess_correction_v5_episode
from futures_agent_os.research_experiment.mvp_r_003 import StructuredModelConfig
from futures_agent_os.agent_orchestration.arch_model_budget import CURRENT_TOTAL_TOKEN_CAP
from futures_agent_os.shared_kernel import EntityId, canonical_json_text, canonical_sha256
from futures_agent_os.shared_kernel.observability import JsonValue

ROOT = Path(__file__).resolve().parents[1]


MANIFEST_PATH = ROOT / "evidence" / "v5-012" / "deployment-data-manifest-shfe-research-2026-09-12.json"
DATA_ROOT = ROOT / "datasets" / "mvp-r-001"
ALLOWED_INSTRUMENTS = frozenset({"SHFE.AG.DOMINANT_OI", "SHFE.CU.DOMINANT_OI"})


def _load_authorized_shfe():
    manifest = cast(dict[str, object], json.loads(MANIFEST_PATH.read_text(encoding="utf-8")))
    if manifest.get("status") != "ACTIVE_RESEARCH_ONLY" or manifest.get("provider") != "SHFE":
        raise RuntimeError("SHFE research manifest is not active")
    if (
        manifest.get("decision_or_execution_use") is not False
        or manifest.get("real_money_or_order_routing") is not False
    ):
        raise RuntimeError("research manifest has an unsafe use boundary")
    expires = datetime.fromisoformat(cast(str, manifest["review_expires_at"]).replace("Z", "+00:00"))
    if expires.tzinfo is None or datetime.now(UTC) >= expires:
        raise RuntimeError("SHFE research manifest review has expired")
    dataset = cast(dict[str, object], manifest["dataset"])
    if dataset.get("quality") != "Q2_RESEARCH" or manifest.get("redistribution") != "FORBIDDEN":
        raise RuntimeError("research manifest quality/use boundary is invalid")
    instruments = frozenset(cast(list[str], dataset["instrument_universe"]))
    if instruments != ALLOWED_INSTRUMENTS:
        raise RuntimeError("research manifest instrument scope is not exactly SHFE AG/CU")
    dataset_id = EntityId.parse(cast(str, dataset["dataset_id"]))
    store = LocalFileDataStore(DATA_ROOT / "normalized", DatasetLayer.NORMALIZED_PIT)
    loaded = store.get(dataset_id)
    expected_hash = cast(str, dataset["content_hash"])
    if loaded.manifest.content_hash != expected_hash:
        raise RuntimeError("local SHFE object does not match the deployment manifest")
    if frozenset(loaded.manifest.instrument_universe) != ALLOWED_INSTRUMENTS:
        raise RuntimeError("local dataset contains an instrument outside SHFE AG/CU")
    return loaded


def _filtered_roster(allowed_manifest_sha: str) -> dict[str, object]:
    source = cast(dict[str, object], json.loads((ROOT / "evidence" / "mvp-r-005" / "roster.json").read_text()))
    episodes = tuple(
        item
        for item in cast(list[object], source["episodes"])
        if cast(dict[str, object], item)["instrument"] in ALLOWED_INSTRUMENTS
    )
    if not episodes:
        raise RuntimeError("frozen roster contains no SHFE episodes")
    payload: dict[str, object] = {
        "schema_version": "restricted-shfe-research.roster.v1",
        "source_roster_sha256": source.get("content_sha256"),
        "manifest_content_hash": allowed_manifest_sha,
        "instrument_scope": tuple(sorted(ALLOWED_INSTRUMENTS)),
        "episodes": episodes,
    }
    return {**payload, "content_sha256": canonical_sha256(cast(JsonValue, payload))}


def run(
    *,
    episode: str | None,
    limit: int,
    execute: bool,
    model: str,
    effort: str,
    provider: str = "custom",
    timeout_seconds: int = 300,
) -> dict[str, object]:
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    if type(timeout_seconds) is not int or timeout_seconds < 1:
        raise ValueError("timeout_seconds must be a positive integer")
    model_config = StructuredModelConfig(
        model,
        effort,
        expected_provider=provider,
        timeout_seconds=timeout_seconds,
        max_output_tokens=CURRENT_TOTAL_TOKEN_CAP,
    )
    dataset = _load_authorized_shfe()
    filtered = _filtered_roster(dataset.manifest.content_hash)
    episodes = cast(tuple[object, ...], filtered["episodes"])
    if episode is not None:
        episodes = tuple(item for item in episodes if cast(dict[str, object], item)["episode_id"] == episode)
        if not episodes:
            raise ValueError("episode is not an approved SHFE episode")
    episodes = episodes[:limit]
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8]
    run_root = DATA_ROOT / "runs" / "restricted-shfe" / run_id
    evidence_root = ROOT / "evidence" / "restricted-shfe" / run_id
    evidence_root.mkdir(parents=True, exist_ok=False)
    run_root.mkdir(parents=True, exist_ok=False)
    roster_payload = {key: value for key, value in filtered.items() if key != "content_sha256"}
    roster_payload["episodes"] = episodes
    roster = {**roster_payload, "content_sha256": canonical_sha256(cast(JsonValue, roster_payload))}
    (evidence_root / "roster.json").write_text(canonical_json_text(cast(JsonValue, roster)) + "\n", encoding="utf-8")
    summary: dict[str, object] = {
        "schema_version": "restricted-shfe-research.run.v1",
        "quality_claim": "RETROSPECTIVE_SMOKE_ONLY_NOT_FORMAL_EVAL_OR_GO",
        "run_id": run_id,
        "status": "PLANNED" if not execute else "RUNNING",
        "manifest": str(MANIFEST_PATH.relative_to(ROOT)),
        "manifest_content_hash": dataset.manifest.content_hash,
        "instrument_scope": tuple(sorted(ALLOWED_INSTRUMENTS)),
        "episode_ids": tuple(cast(str, cast(dict[str, object], item)["episode_id"]) for item in episodes),
        "model": model,
        "reasoning_effort": effort,
        "expected_provider": provider,
        "timeout_seconds": timeout_seconds,
        "real_money_or_order_routing": False,
        "research_only": True,
    }
    if not execute:
        summary["status"] = "PLAN_READY"
        (evidence_root / "run.json").write_text(canonical_json_text(runner._freeze(summary)) + "\n", encoding="utf-8")
        return summary

    overrides = {
        "_stored_datasets": lambda: (dataset,),
        "RUN_ROOT": run_root,
        "EVIDENCE_ROOT": evidence_root,
        "ACTIVE_EXECUTION_MODE": "RESTRICTED_SHFE_RESEARCH",
        "_suite": lambda refs, authority: _restricted_suite(refs, authority, model_config),
        "CORRECTION_V2": False,
        "CORRECTION_V3": True,
        "CORRECTION_V4": False,
        "CORRECTION_V5": True,
        "CODE_REF": "local-002-correction-v5",
    }
    originals = {key: getattr(runner, key) for key in overrides}
    current_episode = None
    checks = []
    try:
        for key, value in overrides.items():
            setattr(runner, key, value)
        issued, result_port, config = runner._issue_episodes(roster)
        issued = tuple(issued)
        if tuple(item.contract.episode_id for item in issued) != summary["episode_ids"]:
            raise RuntimeError("issued episodes do not match the restricted roster")
        workloads = MvpR005ModelWorkloads(OfficialCodexAppServerTransport())
        for item in issued:
            current_episode = item.contract.episode_id
            runner._run_episode(
                item,
                config,
                result_port,
                workloads,
                model_config,
                model_config,
                model_config,
            )
            roster_item = next(raw for raw in episodes if raw["episode_id"] == current_episode)
            check = _verify_episode(run_root / current_episode, roster_item, config)
            checks.append(check)
        summary["status"] = "COMPLETED"
        summary["output_root"] = str(run_root.relative_to(ROOT))
    except Exception as error:
        summary["status"] = "FAILED_CLOSED"
        summary["failed_episode"] = current_episode
        summary["error_type"] = type(error).__name__
        summary["reason_code"] = "RESEARCH_RUN_FAILED"
        raise
    finally:
        summary["episode_checks"] = tuple(checks)
        for key, value in originals.items():
            setattr(runner, key, value)
        (evidence_root / "run.json").write_text(canonical_json_text(runner._freeze(summary)) + "\n", encoding="utf-8")

    return summary


def _verify_episode(directory, roster_item, config):
    def payload(arm):
        return json.loads((directory / f"{arm}.json").read_text(encoding="utf-8"))

    outcome = assess_correction_v5_episode(
        roster_item=roster_item,
        agent_payload=payload("research_agent_loop"),
        single_payload=payload("single_prompt_analyst"),
        agent_markdown=(directory / "research_agent_loop.md").read_text(encoding="utf-8"),
        single_markdown=(directory / "single_prompt_analyst.md").read_text(encoding="utf-8"),
        overlapping_predecessor=False,
        config=config,
    )
    if (
        not all(
            (
                outcome.complete,
                outcome.raw_tool_result_lineage,
                outcome.predicate_metric_binding,
                outcome.verdict_predicate_congruent,
                outcome.four_block_report,
                outcome.stopped_folds_invisible,
                outcome.treatment_view_bound,
            )
        )
        or outcome.pre_experiment_critic_gate
        or outcome.critic_blocked_experiment
    ):
        raise RuntimeError("correction-v5 artifact checks failed")
    return {
        "episode_id": outcome.episode_id,
        "correction_v5_passed": True,
        "agent_verdict": outcome.agent_verdict,
        "single_prompt_verdict": outcome.single_prompt_verdict,
    }


def _restricted_suite(dataset_refs, authority_id, model_config):
    """Build a research-only suite whose universe is exactly AG/CU.

    The normal MVP evaluation suite intentionally requires 3–4 instruments.
    This separate typed flag preserves that gate while allowing the approved
    two-instrument deployment lane to run without smuggling CZCE into scope.
    """

    tools = runner.frozen_mvp_tool_specs(runner.REQUEST_SHA256)
    runtime = runner.FrozenRuntimeIdentity(
        runner.canonical_sha256({"prompt": "restricted-shfe-research"}),
        runner.hashlib.sha256(runner.Path(__file__).read_bytes()).hexdigest(),
        runner.canonical_sha256({"policy": "research-only-no-trading"}),
    )
    return runner.EvaluationSuite(
        runner.semantic_entity_id("evaluation_suite", {"task": "restricted-shfe-research", "roster": "v1"}),
        1,
        canonical_sha256(runner._freeze(asdict(model_config))),
        runtime.agent_sha256,
        runner.canonical_sha256(
            tuple(
                {"name": tool.name, "description": tool.description, "parameters_json": tool.parameters_json}
                for tool in tools
            )
        ),
        runtime.content_sha256,
        authority_id,
        "restricted-shfe-research.evaluator",
        tuple(dataset_refs),
        tuple(sorted(ALLOWED_INSTRUMENTS)),
        "approved-shfe-ag-cu-research.v1",
        "restricted-shfe-research.v1",
        ("decision_brief.v1", "fold_signal_accuracy.v1"),
        runner.MVP_R_REQUIRED_BASELINES,
        30,
        50,
        10,
        3,
        True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the active SHFE AG/CU research-only lane")
    parser.add_argument("--episode")
    parser.add_argument("--limit", type=int, default=1)
    parser.add_argument("--execute", action="store_true", help="invoke the configured research model")
    parser.add_argument("--model", default="gpt-5.6-terra")
    parser.add_argument("--effort", choices=("medium", "high", "xhigh"), default="high")
    parser.add_argument("--provider", default="custom")
    parser.add_argument("--timeout-seconds", type=int, default=300)
    args = parser.parse_args()
    if args.limit < 1 or args.timeout_seconds < 1:
        raise SystemExit("--limit and --timeout-seconds must be positive")
    try:
        result = run(
            episode=args.episode,
            limit=args.limit,
            execute=args.execute,
            model=args.model,
            effort=args.effort,
            provider=args.provider,
            timeout_seconds=args.timeout_seconds,
        )
    except Exception as error:
        raise SystemExit(f"RESEARCH_RUN_FAILED ({type(error).__name__})") from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
