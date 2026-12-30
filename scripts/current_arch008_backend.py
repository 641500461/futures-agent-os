"""Replay original current native research from immutable files, never a DB."""

from pathlib import Path
from futures_agent_os.learning_review.arch_learning import digest, normalized
from futures_agent_os.research_experiment.mvp_r_003 import HypothesisSpec
from futures_agent_os.research_experiment.mvp_r_003.contracts import ResearchFinalVerdict, FinalVerdict
from futures_agent_os.research_experiment.current_ag_daily import run_current_plan
from futures_agent_os.research_experiment.validation_tools import TrustedResearchToolsPort
from prepare_arch008_current_proposal import load_current_stage, freeze_current_registration
import run_grok_learning_experiment as governed


class CurrentFrozenBackend:
    def __init__(self, registration):
        self.registration = registration

    def _original(self):
        config = self.registration
        if config.get("backend") != "arch008-current-ag-daily/1":
            raise ValueError("EXPLICIT_CURRENT_FROZEN_BACKEND_REQUIRED")
        stage, episode = load_current_stage(Path(config["current_stage_path"]), config["current_stage_sha256"])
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
        authority = TrustedResearchToolsPort(
            governed.frozen._key(governed.frozen._master_secret(), "arch008-current-tq-daily-results")
        )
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
