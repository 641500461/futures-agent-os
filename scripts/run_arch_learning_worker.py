"""Explicit disposable ARCH005 learning worker; never a production service switch."""

from __future__ import annotations

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path
import sys

from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from futures_agent_os.learning_review.arch_learning import LearningWorker, normalized  # noqa: E402
from futures_agent_os.research_experiment.mvp_r_003 import MvpR003ExperimentAdapter  # noqa: E402
from futures_agent_os.research_experiment.mvp_r_003.contracts import HypothesisSpec  # noqa: E402
import run_grok_learning_experiment as governed  # noqa: E402


CRITERION_POLICY = "mvp-r003-relative-comparisons/v1"


def registered_hypothesis(config, episode, validation_config):
    """Explicit native proposals retain identity; legacy templates remain supported.

    The supported policy evaluates fixed relative comparisons. It does not claim
    to interpret or prove the hypothesis's unrestricted prose falsifier.
    """
    explicit = "explicit_hypothesis" in config
    policy = "criterion_policy" in config
    if explicit != policy:
        raise ValueError("NEED_MORE_DATA:EXPLICIT_HYPOTHESIS_AND_POLICY_REQUIRED")
    if not explicit:
        return governed.frozen._template_hypothesis(episode, validation_config)
    if config["criterion_policy"] != CRITERION_POLICY:
        raise ValueError("NEED_MORE_DATA:UNSUPPORTED_CRITERION_POLICY")
    if config.get("horizon") != "daily-close":
        raise ValueError("NEED_MORE_DATA:CRITERION_POLICY_SUPPORTS_DAILY_CLOSE_ONLY")
    hypothesis = HypothesisSpec.hydrate(config["explicit_hypothesis"])
    if dict(hypothesis.parameters).get("direction") != "FOLLOW":
        raise ValueError("NEED_MORE_DATA:CRITERION_POLICY_SUPPORTS_FOLLOW_ONLY")
    if hypothesis.market_condition != episode.market_state or hypothesis.primary_metric != "signal_accuracy":
        raise ValueError("NEED_MORE_DATA:CRITERION_POLICY_MARKET_OR_METRIC_MISMATCH")
    # instantiate below checks DSL, references and exact frozen parameters.
    MvpR003ExperimentAdapter().instantiate(episode, hypothesis, validation_config, code_ref=governed.code_ref())
    return hypothesis


class GovernedReplayBackend:
    """Existing GROK006 authorized PIT daily data and its five deterministic tools.

    A registered mapping states which hypothesis is being tested for a specific
    strategy/version/scope/horizon. It cannot be inferred from the trade's PnL.
    Original hypothesis and plan are frozen before execute_replay sees results.
    Rehydration revalidates the authorization and all frozen inputs after restart.
    """

    def __init__(self, registration: dict) -> None:
        self.registration = registration

    def _prepare(self, source):
        config = self.registration
        if config["instrument"] != source["instrument"] or config["strategy_ref"] != source["strategy_ref"]:
            raise ValueError("NEED_MORE_DATA:NO_REGISTERED_APPLICABLE_HYPOTHESIS")
        try:
            selected, authority, validation_config = governed._issue_shfe_episode(config["research_episode_id"])
        except (FileNotFoundError, ValueError) as exc:
            raise ValueError("NEED_MORE_DATA:GOVERNED_DATA_OR_AUTHORIZATION_UNAVAILABLE") from exc
        # Cross-contract research mapping is explicit and limited to one variety;
        # underlying/main-series daily bars cannot be represented as exit Q4.
        if not all(
            isinstance(config[field], str) and config[field].strip()
            for field in ("strategy_version", "horizon", "decision_scope")
        ):
            raise ValueError("registered strategy version, horizon and decision scope are required")
        instrument = selected.contract.instrument

        def variety(value):
            import re

            parts = value.replace("_", ".").split(".")
            return parts[0].upper(), re.sub(r"[0-9]", "", parts[1]).upper()

        if variety(instrument) != variety(source["instrument"]):
            raise ValueError("REGISTERED_RESEARCH_VARIETY_MISMATCH")
        hypothesis = registered_hypothesis(config, selected.contract, validation_config)
        plan = MvpR003ExperimentAdapter().instantiate(
            selected.contract, hypothesis, validation_config, code_ref=governed.code_ref()
        )
        import hashlib

        deployment_ref = "evidence/v5-012/deployment-data-manifest-shfe-research-2026-09-12.json"
        deployment = json.loads((ROOT / deployment_ref).read_text())
        backend_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        prepared = normalized(
            {
                "schema": "arch005.frozen-research.v1",
                "hypothesis": hypothesis.to_dict(),
                "plan": plan.to_dict(),
                "registration": config,
                "binding": {
                    "hypothesis_ref": hypothesis.identity,
                    "strategy_ref": config["strategy_ref"],
                    "strategy_version": config["strategy_version"],
                    "scope": {"instrument": source["instrument"], "decision_scope": config["decision_scope"]},
                    "horizon": config["horizon"],
                },
                "dataset_manifest_sha256": selected.contract.dataset_ref.content_sha256,
                "research_episode_id": selected.contract.episode_id,
                "research_instrument": instrument,
                "record_count": len(selected.records),
                "market_cutoff": selected.contract.market_cutoff,
                "acquired_at": selected.contract.acquired_at,
                "validation_config": validation_config.content_sha256,
                "research_episode_input": selected.contract.to_dict(),
                "backend_source_sha256": backend_hash,
                "data_authorization": {
                    "deployment_ref": deployment_ref,
                    "deployment_sha256": hashlib.sha256((ROOT / deployment_ref).read_bytes()).hexdigest(),
                    "allowed_use": deployment["allowed_use"],
                    "source_terms_ref": deployment["source_terms_ref"],
                    "coverage_start": deployment["dataset"]["coverage_start"],
                    "coverage_end": deployment["dataset"]["coverage_end"],
                    "quality_boundary": deployment["quality_boundary"],
                    "retention": deployment["retention"],
                    "review_expires_at": deployment["review_expires_at"],
                },
                "tradable": False,
                "promotion_allowed": False,
                "implementation_kind": "DETERMINISTIC_GROK006_FIVE_TOOL_REPLAY",
                **(
                    {
                        "criterion_policy": CRITERION_POLICY,
                        "verdict_scope": "REGISTERED_RELATIVE_COMPARISONS_NOT_FREE_TEXT_HYPOTHESIS_TRUTH",
                    }
                    if "explicit_hypothesis" in config
                    else {}
                ),
            }
        )
        return prepared, selected, authority, validation_config, hypothesis, plan

    def prepare(self, source):
        return self._prepare(source)[0]

    def run(self, frozen):
        source = {
            "instrument": frozen["binding"]["scope"]["instrument"],
            "strategy_ref": frozen["binding"]["strategy_ref"],
        }
        prepared, selected, authority, config, hypothesis, plan = self._prepare(source)
        if prepared != frozen:
            raise ValueError("FROZEN_REPLAY_INPUTS_CHANGED")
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
        verdict = governed.frozen._deterministic_verdict(hypothesis, result)
        payload = {
            "schema": "grok-learning-experiment.v1",
            "research_episode_id": selected.contract.episode_id,
            "instrument": selected.contract.instrument,
            "source": "SHFE official daily futures archive",
            "mode": "RETROSPECTIVE_SEALED_REPLAY",
            "tradable": False,
            "dataset_manifest_sha256": frozen["dataset_manifest_sha256"],
            "record_count": len(selected.records),
            "market_cutoff": selected.contract.market_cutoff,
            "acquired_at": selected.contract.acquired_at,
            "source_code_ref": plan.code_ref,
            "hypothesis": hypothesis.to_dict(),
            "plan": plan.to_dict(),
            "result": result.to_dict(),
            "verdict": verdict.to_dict(),
            "promotion_allowed": False,
            **(
                {
                    "criterion_policy": CRITERION_POLICY,
                    "verdict_scope": frozen["verdict_scope"],
                }
                if "explicit_hypothesis" in self.registration
                else {}
            ),
        }
        payload["content_sha256"] = governed.canonical_sha256(payload)
        return normalized(payload)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--registration", required=True, type=Path)
    parser.add_argument("--installed-runtime", type=Path)
    parser.add_argument("--steps", type=int, default=1)
    parser.add_argument("--forever", action="store_true", help="poll durably until interrupted")
    parser.add_argument("--poll-seconds", type=float, default=1)
    args = parser.parse_args()
    if args.steps < 1 or args.poll_seconds < 0:
        parser.error("steps must be positive and poll interval nonnegative")
    engine = create_engine(args.database_url)
    installed = json.loads(args.installed_runtime.read_text()) if args.installed_runtime else None
    worker = LearningWorker(
        engine,
        GovernedReplayBackend(json.loads(args.registration.read_text())),
        installed_config=None
        if installed is None
        else (installed["account_id"], installed["decision_scope"], installed["config_version"]),
    )
    try:
        import itertools

        iterations = itertools.count() if args.forever else range(args.steps)
        for _ in iterations:
            print(json.dumps({"at": datetime.now(UTC).isoformat(), "work": worker.step()}), flush=True)
            time.sleep(args.poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
