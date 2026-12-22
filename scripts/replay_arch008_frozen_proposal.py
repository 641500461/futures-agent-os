"""Verify, or explicitly replay, one already-frozen native research proposal.

Local historical research only. No model, publication, activation or trading
writer is called. Input identity and recompiled design must match before tools.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path

from futures_agent_os.agent_orchestration.research_proposals import proposal_semantic_key, validate_proposal
from futures_agent_os.learning_review.grok_candidate_validation import hydrate_experiment
from run_arch_learning_worker import GovernedReplayBackend


def verify_frozen(catalog_path, *, expected_sha256, hypothesis_ref):
    content = catalog_path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError("FROZEN_CATALOG_SHA256_MISMATCH")
    catalog = json.loads(content)
    if catalog.get("schema_version") != "arch008-research-proposals/1" or len(catalog["entries"]) != 1:
        raise ValueError("EXACT_SINGLE_FROZEN_PROPOSAL_REQUIRED")
    entry = catalog["entries"][0]
    validate_proposal(entry)
    if entry["research_binding"]["hypothesis_ref"] != hypothesis_ref:
        raise ValueError("FROZEN_HYPOTHESIS_IDENTITY_MISMATCH")
    now = datetime.now(UTC)
    if not datetime.fromisoformat(entry["prepared_at"]) <= now < datetime.fromisoformat(entry["expires_at"]):
        raise ValueError("FROZEN_PROPOSAL_NOT_CURRENT_FOR_RESEARCH_REPLAY")
    backend = GovernedReplayBackend(entry["registration"])
    source = {"instrument": entry["registration"]["instrument"], "strategy_ref": entry["registration"]["strategy_ref"]}
    if backend.prepare(source) != entry["prepared"]:
        raise ValueError("ORIGINAL_FROZEN_DESIGN_CHANGED_BEFORE_TOOLS")
    return entry, backend


def replay_frozen(entry, backend, *, record=None):
    # Exactly one bounded five-tool invocation; no result-based retry or choice.
    result = backend.run(entry["prepared"])
    if record is not None:
        record["experiment_observation"] = result
    if result["hypothesis"] != entry["prepared"]["hypothesis"] or result["plan"] != entry["prepared"]["plan"]:
        raise ValueError("EXPERIMENT_CHANGED_FROZEN_DESIGN")
    if (
        result.get("criterion_policy") != entry["prepared"]["criterion_policy"]
        or result.get("verdict_scope") != entry["prepared"]["verdict_scope"]
    ):
        raise ValueError("EXPERIMENT_CHANGED_VERDICT_POLICY_SCOPE")
    _, _, packet, _ = hydrate_experiment(result)
    if not packet.complete or any(run.status != "SUCCESS" for run in packet.tool_runs):
        raise ValueError("EXPERIMENT_INCOMPLETE_NEED_MORE_DATA")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--hypothesis-ref", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--execute-experiment", action="store_true")
    args = parser.parse_args()
    record_path = args.output.with_suffix(".run.json")
    if args.output.exists() or record_path.exists():
        raise ValueError("NEW_EXPERIMENT_OUTPUT_PATHS_REQUIRED")
    record = {
        "status": "STARTED",
        "started_at": datetime.now(UTC).isoformat(),
        "catalog_sha256": args.catalog_sha256,
        "hypothesis_ref": args.hypothesis_ref,
        "model_called": False,
        "sql_publication_performed": False,
        "activation_performed": False,
        "execution_authority": False,
        "requested_experiment": args.execute_experiment,
        "scope": "RETROSPECTIVE_RESEARCH_POLICY_ONLY_NOT_CURRENT_EDGE_OR_STRATEGY_QUALIFICATION",
    }
    try:
        entry, backend = verify_frozen(
            args.catalog, expected_sha256=args.catalog_sha256, hypothesis_ref=args.hypothesis_ref
        )
        record.update(status="VERIFIED_BEFORE_TOOLS", semantic_key=proposal_semantic_key(entry))
        # Persist verification BEFORE any experiment is invoked.
        args.output.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(json.dumps(record, indent=2) + "\n")
        result = (
            replay_frozen(entry, backend, record=record) if args.execute_experiment else {"verification_only": True}
        )
        args.output.write_text(json.dumps(result, indent=2) + "\n")
        record["status"] = "EXPERIMENT_COMPLETED" if args.execute_experiment else "VERIFIED_NO_TOOLS_EXECUTED"
    except Exception as error:
        record.update(status="FAILED", failure_kind=type(error).__name__)
        raise
    finally:
        record["finished_at"] = datetime.now(UTC).isoformat()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        record_path.write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
