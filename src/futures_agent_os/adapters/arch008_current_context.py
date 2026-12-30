"""Replay/freeze native current research without CLI imports or database access.

Keys are supplied by the local composition root under the existing distinct
research authority namespaces. This module never reads credentials or starts a
model, source fetch, worker, publication or trading command.
"""

from __future__ import annotations
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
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
    current_code_ref,
)
from futures_agent_os.research_experiment.mvp_validation import DatasetAuthorizationAuthority
from futures_agent_os.research_experiment.validation_tools import ValidationConfig
from futures_agent_os.learning_review.arch_learning import normalized, digest
from futures_agent_os.research_experiment.mvp_r_003 import HypothesisSpec
from futures_agent_os.research_experiment.mvp_r_003.contracts import ResearchFinalVerdict, FinalVerdict
from futures_agent_os.research_experiment.current_ag_daily import run_current_plan
from futures_agent_os.research_experiment.validation_tools import TrustedResearchToolsPort


def load_current_stage(path: Path, expected_sha256: str, *, data_authority_key: bytes):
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
    if not root.is_relative_to(Path(__file__).resolve().parents[3]):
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
        data_authority_key,
        {manifest_hash: stage["source_refs"]["grant_sha256"]},
        frozenset({"sha256:" + "0" * 64}),
        frozenset({NORMALIZER}),
    )
    source_revision = dataset.manifest.provenance.source_revision
    if not source_revision:
        raise ValueError("CURRENT_SOURCE_REVISION_REQUIRED")
    source = CurrentDailyDataset(
        dataset,
        records,
        tuple("research-bar:" + str(ref) for ref in dataset.manifest.upstream_manifest_ids),
        source_revision,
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


class CurrentFrozenBackend:
    def __init__(self, registration, *, data_authority_key: bytes, result_authority_key: bytes):
        self.registration = registration
        self.data_authority_key = data_authority_key
        self.result_authority_key = result_authority_key

    def _original(self):
        config = self.registration
        if config.get("backend") != "arch008-current-ag-daily/1":
            raise ValueError("EXPLICIT_CURRENT_FROZEN_BACKEND_REQUIRED")
        stage, episode = load_current_stage(
            Path(config["current_stage_path"]),
            config["current_stage_sha256"],
            data_authority_key=self.data_authority_key,
        )
        hypothesis = HypothesisSpec.hydrate(config["explicit_hypothesis"])
        _, registration, prepared = freeze_current_registration(
            episode, hypothesis, stage, Path(config["current_stage_path"]), config["current_stage_sha256"]
        )
        if registration != config:
            raise ValueError("ORIGINAL_CURRENT_REGISTRATION_CHANGED")
        return episode, hypothesis, prepared

    def prepare(self, source):
        config = self.registration
        if source["instrument"] != config["instrument"] or source["strategy_ref"] != config["strategy_ref"]:
            raise ValueError("ORIGINAL_CURRENT_APPLICABILITY_MISMATCH")
        return self._original()[2]

    def run(self, frozen):
        episode, hypothesis, prepared = self._original()
        if prepared != frozen:
            raise ValueError("ORIGINAL_CURRENT_FROZEN_DESIGN_CHANGED")
        authority = TrustedResearchToolsPort(self.result_authority_key)
        observed = run_current_plan(episode, hypothesis, frozen, result_authority=authority)
        packet = observed["raw_packet"]
        result_ref = "experiment-result://" + packet["packet_id"] + "/" + packet["content_sha256"]
        verdict = ResearchFinalVerdict(
            "current-policy-" + packet["packet_id"],
            FinalVerdict(observed["policy_verdict"]),
            hypothesis.identity,
            hypothesis.falsification_condition,
            (result_ref,),
            "Registered retained-fold comparison only; no free-text truth, lesson or strategy qualification",
        )
        payload = normalized(
            {
                "schema": "grok-learning-experiment.v1",
                "research_episode_id": episode.contract.episode_id,
                "instrument": episode.contract.instrument,
                "source": "tqsdk exact native daily bars",
                "mode": "RETROSPECTIVE_SEALED_REPLAY",
                "tradable": False,
                "promotion_allowed": False,
                "dataset_manifest_sha256": frozen["dataset_manifest_sha256"],
                "record_count": 40,
                "market_cutoff": episode.contract.market_cutoff,
                "acquired_at": episode.contract.acquired_at,
                "source_code_ref": frozen["plan"]["code_ref"],
                "hypothesis": frozen["hypothesis"],
                "plan": frozen["plan"],
                "result": packet,
                "verdict": verdict.to_dict(),
                "criterion_policy": frozen["criterion_policy"],
                "verdict_scope": frozen["verdict_scope"],
                "treatment_metric_view": observed["treatment_metric_view"],
                "stopped_policy_metrics": {
                    k: v for k, v in observed.items() if k not in ("raw_packet", "treatment_metric_view")
                },
                "validation_config_value": frozen["validation_config_value"],
            }
        )
        payload["content_sha256"] = digest(payload)
        return payload
