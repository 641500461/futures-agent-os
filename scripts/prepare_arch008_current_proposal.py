"""One explicit native proposal call on hash-pinned current contract daily stage.

Defaults to verifying the frozen stage only. No experiment, SQL publication,
strategy activation or owner command is performed.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.adapters.tqsdk_research_bars import validate_grant
from futures_agent_os.reference_market_data import (
    DatasetLayer,
    LocalFileDataStore,
    PointInTimeRecord,
    dataset_manifest_sha256,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from futures_agent_os.research_experiment.current_ag_daily import (
    CurrentDailyDataset,
    NORMALIZER,
    CURRENT_POLICY,
    CURRENT_POLICY_V1,
    CURRENT_CRITERIA,
    issue_current_daily_episode,
    prepare_current_plan,
    current_observation_evidence,
    current_code_ref,
)
from futures_agent_os.research_experiment.mvp_validation import DatasetAuthorizationAuthority
from futures_agent_os.research_experiment.validation_tools import ValidationConfig
from futures_agent_os.learning_review.arch_learning import normalized, digest
from prepare_arch008_research_proposals import (
    SupportedNativeWorkloads,
    RecordingBoundedTransport,
    StructuredModelConfig,
)
import run_grok_learning_experiment as governed


def load_current_stage(path, expected_sha256):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("EXACT_CURRENT_STAGE_SHA256_REQUIRED")
    stage = json.loads(raw)
    if (
        stage.get("schema_version") != "arch008-current-research-stage/1"
        or stage["criterion_policy"] not in {CURRENT_POLICY, CURRENT_POLICY_V1}
        or stage["criterion_parameters"] != CURRENT_CRITERIA
    ):
        raise ValueError("EXACT_CURRENT_POLICY_STAGE_REQUIRED")
    if stage["strategy_ref"] != "grok-bot-discretionary-v1" or stage["strategy_version"] != "grok-bot-discretionary-v1":
        raise ValueError("EXISTING_DISCRETIONARY_STRATEGY_ATTRIBUTION_REQUIRED")
    grant = json.loads(Path(stage["source_refs"]["grant_path"]).read_text())
    if (
        validate_grant(grant, datetime.now(UTC), instrument=stage["episode"]["instrument"])
        != stage["source_refs"]["grant_sha256"]
    ):
        raise ValueError("CURRENT_SOURCE_GRANT_CHANGED_OR_EXPIRED")
    root = Path(stage["derived_root"]).resolve()
    if not root.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("REPOSITORY_OWNED_DERIVED_DATA_REQUIRED")
    dataset = LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(EntityId.parse(stage["derived_dataset_id"]))
    manifest_hash = dataset_manifest_sha256(dataset.manifest)
    if manifest_hash != stage["derived_manifest_sha256"]:
        raise ValueError("CURRENT_DERIVED_MANIFEST_CHANGED")
    records = tuple(
        PointInTimeRecord(RecordedAt.parse(row["event_time"]), RecordedAt.parse(row["available_time"]), row["values"])
        for row in json.loads(dataset.content)
    )
    authority = DatasetAuthorizationAuthority(
        "arch008.current-tq-ag-daily",
        governed.frozen._key(governed.frozen._master_secret(), "arch008-current-tq-daily-data"),
        {manifest_hash: stage["source_refs"]["grant_sha256"]},
        frozenset({"sha256:" + "0" * 64}),
        frozenset({NORMALIZER}),
    )
    source = CurrentDailyDataset(
        dataset,
        records,
        tuple("research-bar:" + str(ref) for ref in dataset.manifest.upstream_manifest_ids),
        dataset.manifest.provenance.source_revision,
    )
    config = ValidationConfig.hydrate(stage["validation_config"])
    episode = issue_current_daily_episode(
        source,
        authority=authority,
        provider_contract_sha256=stage["source_refs"]["grant_sha256"],
        config=config,
        cost_assumption_ref=stage["episode"]["cost_ref"]["uri"],
        rule_ref=stage["episode"]["rule_ref"]["uri"],
        advisory_horizon=stage["advisory_horizon"],
        criterion_policy=stage["criterion_policy"],
    )
    if (
        normalized(episode.contract.to_dict()) != stage["episode"]
        or normalized(episode.data_authorization) != stage["data_authorization"]
    ):
        raise ValueError("ORIGINAL_CURRENT_STAGE_EPISODE_CHANGED")
    return stage, episode


def validate_current_expiry(stage, expires):
    if expires.tzinfo is None or expires > datetime.fromisoformat(stage["advisory_horizon"]["target_close"]):
        raise ValueError("CURRENT_PROPOSAL_EXPIRY_EXCEEDS_CANONICAL_TARGET_CLOSE")


def freeze_current_registration(episode, hypothesis, stage, stage_path, stage_sha256):
    binding = {
        "hypothesis_ref": hypothesis.identity,
        "strategy_ref": stage["strategy_ref"],
        "strategy_version": stage["strategy_version"],
        "scope": {"instrument": episode.contract.instrument, "decision_scope": stage["decision_scope"]},
        "horizon": "daily-close",
    }
    registration = {
        "backend": "arch008-current-ag-daily/1",
        "instrument": episode.contract.instrument,
        "strategy_ref": stage["strategy_ref"],
        "strategy_version": stage["strategy_version"],
        "decision_scope": stage["decision_scope"],
        "horizon": "daily-close",
        "criterion_policy": episode.criterion_policy,
        "research_episode_id": episode.contract.episode_id,
        "explicit_hypothesis": hypothesis.to_dict(),
        "current_stage_path": str(stage_path.resolve()),
        "current_stage_sha256": stage_sha256,
    }
    prepared = prepare_current_plan(episode, hypothesis, code_ref=current_code_ref())
    prepared.update(
        schema="arch008.frozen-current-research.v1",
        binding=binding,
        registration=registration,
        dataset_manifest_sha256=stage["derived_manifest_sha256"],
        research_instrument=episode.contract.instrument,
        research_episode_id=episode.contract.episode_id,
        validation_config=episode.config.content_sha256,
        validation_config_value=episode.config.to_dict(),
        record_count=40,
    )
    return normalized(binding), normalized(registration), normalized(prepared)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage", required=True, type=Path)
    p.add_argument("--stage-sha256", required=True)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--runner", required=True, type=Path)
    p.add_argument("--expires-at", required=True)
    p.add_argument("--generate-native", action="store_true")
    args = p.parse_args()
    expires = datetime.fromisoformat(args.expires_at)
    if expires.tzinfo is None or expires <= datetime.now(UTC):
        raise ValueError("EXPLICIT_FUTURE_EXPIRY_REQUIRED")
    recordpath = args.output.with_suffix(".run.json")
    if args.output.exists() or recordpath.exists():
        raise ValueError("NEW_PRIVATE_CURRENT_OUTPUT_REQUIRED")
    record = {
        "status": "STARTED",
        "model_called": False,
        "experiment_executed": False,
        "sql_publication_performed": False,
        "activation_performed": False,
    }
    try:
        stage, episode = load_current_stage(args.stage, args.stage_sha256)
        validate_current_expiry(stage, expires)
        record.update(
            status="CURRENT_STAGE_VERIFIED_BEFORE_MODEL",
            stage_sha256=args.stage_sha256,
            criterion_policy=CURRENT_POLICY,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        recordpath.write_text(json.dumps(record, indent=2) + "\n")
        entries = []
        if args.generate_native:
            if stage["criterion_policy"] != CURRENT_POLICY:
                raise ValueError("NEW_GENERATION_REQUIRES_CURRENT_POLICY_VERSION")
            if not args.runner.is_file():
                raise ValueError("EXPLICIT_PINNED_OFFICIAL_RUNNER_REQUIRED")
            transport = RecordingBoundedTransport(
                OfficialCodexAppServerTransport(codex_bin=str(args.runner.resolve())), record
            )
            workloads = SupportedNativeWorkloads(transport)
            record["model_called"] = True
            hypotheses, receipt = workloads.generate_hypotheses(
                episode.contract,
                StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60, max_output_tokens=50_000),
                validation_config=episode.config,
                criterion_policy=CURRENT_POLICY,
                advisory_horizon=stage["advisory_horizon"],
                observation_evidence=current_observation_evidence(episode),
            )
            record.update(
                generation_receipt=asdict(receipt),
                generation_status=workloads.last_generation_status,
                generated_hypotheses=[value.to_dict() for value in hypotheses],
                validation_failures=[],
            )
            semantic = set()
            for hypothesis in hypotheses:
                try:
                    binding, registration, prepared = freeze_current_registration(
                        episode, hypothesis, stage, args.stage, args.stage_sha256
                    )
                    # Hypothesis prose/IDs do not create independent compiled tests.
                    key = digest(
                        {"params": hypothesis.parameters, "policy": CURRENT_POLICY, "stage": args.stage_sha256}
                    )
                    if key in semantic:
                        raise ValueError("CURRENT_COMPILED_POLICY_SEMANTIC_DUPLICATE")
                    entries.append(
                        {
                            "research_binding": binding,
                            "prepared": prepared,
                            "registration": registration,
                            "native_receipt": asdict(receipt),
                            "prepared_at": datetime.now(UTC).isoformat(),
                            "expires_at": expires.isoformat(),
                            "current_stage_path": str(args.stage.resolve()),
                            "current_stage_sha256": args.stage_sha256,
                        }
                    )
                    semantic.add(key)
                except (ValueError, KeyError, TypeError) as error:
                    record["validation_failures"].append(
                        {
                            "hypothesis_ref": hypothesis.identity,
                            "failure_kind": type(error).__name__,
                            "reason": str(error),
                        }
                    )
        args.output.write_text(
            json.dumps(
                normalized({"schema_version": "arch008-current-native-proposals/1", "entries": entries}), indent=2
            )
            + "\n"
        )
        record["status"] = (
            "VERIFIED_NO_MODEL"
            if not args.generate_native
            else "PROPOSALS_FROZEN"
            if entries
            else "NO_SUPPORTED_CURRENT_PROPOSAL"
        )
    except Exception as error:
        record.update(status="FAILED", failure_kind=type(error).__name__)
        if hasattr(error, "evidence_payload"):
            record["failure_observation"] = error.evidence_payload()
        raise
    finally:
        recordpath.parent.mkdir(parents=True, exist_ok=True)
        recordpath.write_text(json.dumps(normalized(record), indent=2) + "\n")


if __name__ == "__main__":
    main()
