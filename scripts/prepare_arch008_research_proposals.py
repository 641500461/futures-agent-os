"""Bounded native historical hypothesis proposals; never a trading entrypoint.

Writes a new local proposal catalog, not the installed learning registry. Each
proposal is frozen before any experiment. Invalid model outputs and executable
validation failures remain in the run record. No template fallback is allowed.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path

from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.research_proposals import proposal_semantic_key, validate_proposal
from futures_agent_os.learning_review.arch_learning import normalized
from futures_agent_os.adapters.arch008_native_research import (
    HYPOTHESIS_SCHEMA as HYPOTHESIS_SCHEMA,
    SupportedNativeWorkloads,
    RecordingBoundedTransport,
    StructuredModelConfig,
)

from run_arch_learning_worker import CRITERION_POLICY, GovernedReplayBackend
import run_grok_learning_experiment as governed


NATIVE_CONTRACT = "arch008-native-supported-proposals/2"


def prepare_catalog(registration, *, workloads, model_config, expires_at, record):
    # Resolve the existing governed repository-owned dataset, never an external
    # donor checkout through a data-directory symlink.
    data_root = governed.frozen.DATA_ROOT
    repository = governed.ROOT.resolve()
    for path in (data_root, data_root / "normalized"):
        if not path.resolve().is_relative_to(repository):
            raise ValueError("REPOSITORY_OWNED_RESEARCH_DATA_REQUIRED")
    selected, _, validation_config = governed._issue_shfe_episode(registration["research_episode_id"])
    # No experiment or outcome is requested before generation and freezing.
    hypotheses, receipt = workloads.generate_hypotheses(
        selected.contract, model_config, validation_config=validation_config
    )
    record.update(
        generation_receipt=asdict(receipt),
        generated_hypotheses=[hypothesis.to_dict() for hypothesis in hypotheses],
        validation_failures=[],
        generation_contract=NATIVE_CONTRACT,
        generation_status=getattr(workloads, "last_generation_status", "PROPOSED"),
        generation_reason=getattr(workloads, "last_generation_reason", "TEST_FIXTURE_ONLY"),
        historical_scope="RETROSPECTIVE_RESEARCH_ONLY_NOT_CURRENT_MARKET_FIELDS_OR_VALIDATED_STRATEGY",
    )
    entries = []
    seen_semantics = set()
    for hypothesis in hypotheses:
        config = {
            **registration,
            "explicit_hypothesis": hypothesis.to_dict(),
            "criterion_policy": CRITERION_POLICY,
        }
        try:
            prepared = GovernedReplayBackend(config).prepare(
                {"instrument": config["instrument"], "strategy_ref": config["strategy_ref"]}
            )
            entry = normalized(
                {
                    "research_binding": prepared["binding"],
                    "registration": config,
                    "prepared": prepared,
                    "native_receipt": asdict(receipt),
                    "prepared_at": datetime.now(UTC).isoformat(),
                    "expires_at": expires_at.isoformat(),
                }
            )
            validate_proposal(entry)
            semantic = proposal_semantic_key(entry)
            if semantic in seen_semantics:
                raise ValueError("RESEARCH_PROPOSAL_SEMANTIC_DUPLICATE")
        except (ValueError, TypeError, KeyError) as error:
            record["validation_failures"].append(
                {"hypothesis_ref": hypothesis.identity, "failure_kind": type(error).__name__, "reason": str(error)}
            )
        else:
            seen_semantics.add(semantic)
            entries.append(entry)
    return {"schema_version": "arch008-research-proposals/1", "entries": entries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registration", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--runner", required=True, type=Path)
    parser.add_argument("--expires-at", required=True)
    args = parser.parse_args()
    expires_at = datetime.fromisoformat(args.expires_at)
    if expires_at.tzinfo is None or expires_at <= datetime.now(UTC):
        raise ValueError("future explicit proposal expiry required")
    if args.output.exists() or args.output.with_suffix(".run.json").exists():
        raise ValueError("new output paths required; previous generation evidence must be preserved")
    if not args.runner.is_file():
        raise ValueError("explicit pinned official runner required")
    record = {
        "status": "STARTED",
        "model": "gpt-6.1-sol",
        "reasoning_effort": "low",
        "execution_authority": False,
        "activation_performed": False,
        "experiment_executed": False,
        "runner": str(args.runner.resolve()),
    }
    transport = OfficialCodexAppServerTransport(codex_bin=str(args.runner.resolve()))

    try:
        catalog = prepare_catalog(
            json.loads(args.registration.read_text()),
            workloads=SupportedNativeWorkloads(RecordingBoundedTransport(transport, record)),
            model_config=StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60, max_output_tokens=50_000),
            expires_at=expires_at,
            record=record,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(catalog, indent=2) + "\n")
        record["status"] = (
            "PROPOSALS_FROZEN"
            if catalog["entries"]
            else "UNSUPPORTED_GENERATION_SEMANTICS"
            if record["generated_hypotheses"]
            else "DECLINED_NO_SUPPORTED_HYPOTHESIS"
        )
    except Exception as error:
        # Raw provider messages may contain environment details. Preserve the
        # failure type; transport retains its own controlled receipt behavior.
        record.update(status="FAILED", failure_kind=type(error).__name__)
        if hasattr(error, "evidence_payload"):
            record["failure_observation"] = error.evidence_payload()
        raise
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.with_suffix(".run.json").write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
