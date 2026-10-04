"""Replay one registered hypothesis on governed official daily research data.

This is an offline research command. It cannot create simulation orders or
activate lessons or strategies. The frozen MVP-R-003 dataset authority and
deterministic tools remain the owners of data qualification and metrics.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text

from futures_agent_os.adapters import OFFICIAL_RESEARCH_SERIES_NORMALIZER
from futures_agent_os.learning_review.grok_candidate_validation import registered_baseline_ref, validation_binding
from futures_agent_os.reference_market_data import (
    DatasetLayer,
    LocalFileDataStore,
    dataset_manifest_sha256,
    sha256_digest,
)
from futures_agent_os.research_experiment import DatasetAuthorizationAuthority, stratified_replay_candidates
from futures_agent_os.research_experiment.mvp_r_003 import MvpR003ExperimentAdapter
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import run_mvp_r_003_discovery as frozen  # noqa: E402


def code_ref() -> str:
    paths = (
        "scripts/run_grok_learning_experiment.py",
        "scripts/run_mvp_r_003_discovery.py",
        "src/futures_agent_os/research_experiment/mvp_r_003/experiment_adapter.py",
        "src/futures_agent_os/research_experiment/validation_tools.py",
        "src/futures_agent_os/research_experiment/mvp_replay.py",
    )
    digest = hashlib.sha256()
    for relative in paths:
        digest.update(relative.encode())
        digest.update(b"\0")
        digest.update((ROOT / relative).read_bytes())
    return f"source-sha256:{digest.hexdigest()}"


def _restricted_suite(dataset_ref, authority_id: str):
    # The frozen Discovery evaluation suite requires at least three markets.
    # GROK-006 has one qualified SHFE dataset with two registered instruments;
    # the domain contract explicitly supports this narrower research scope.
    model_config = frozen._model_config()
    tools = frozen.frozen_mvp_tool_specs(frozen.REQUEST_SHA256)
    runtime = frozen.FrozenRuntimeIdentity(
        canonical_sha256({"prompt": "grok-006-shfe-replay"}),
        hashlib.sha256(Path(frozen.__file__).read_bytes()).hexdigest(),
        canonical_sha256({"policy": "restricted-shfe-research-only"}),
    )
    return frozen.EvaluationSuite(
        frozen.semantic_entity_id("evaluation_suite", {"task": "GROK-006", "scope": "SHFE_RESEARCH"}),
        1,
        model_config.content_sha256,
        runtime.agent_sha256,
        canonical_sha256(
            tuple(
                {"name": tool.name, "description": tool.description, "parameters_json": tool.parameters_json}
                for tool in tools
            )
        ),
        runtime.content_sha256,
        authority_id,
        "grok-006.shfe-research-evaluator",
        (dataset_ref,),
        tuple(dataset_ref.instrument_universe),
        frozen.MVP_R_EPISODE_SELECTION_RULE,
        "grok-006.shfe-replay.v1",
        ("result_sensitivity.v1", "critic_increment.v1"),
        frozen.MVP_R_REQUIRED_BASELINES,
        30,
        50,
        10,
        3,
        restricted_research_scope=True,
    )


def _issue_shfe_episode(episode_id: str):
    deployment = json.loads(
        (ROOT / "evidence/v5-012/deployment-data-manifest-shfe-research-2026-09-12.json").read_text(encoding="utf-8")
    )
    if (
        deployment["status"] != "ACTIVE_RESEARCH_ONLY"
        or datetime.now(UTC) >= datetime.fromisoformat(deployment["review_expires_at"].replace("Z", "+00:00"))
        or deployment["decision_or_execution_use"] is not False
    ):
        raise ValueError("SHFE research deployment authorization is unavailable")
    store = LocalFileDataStore(frozen.DATA_ROOT / "normalized", DatasetLayer.NORMALIZED_PIT)
    dataset = store.get(EntityId.parse(deployment["dataset"]["dataset_id"]))
    records = frozen._records(dataset)
    if (
        dataset.manifest.content_hash != deployment["dataset"]["content_hash"]
        or len(records) != deployment["dataset"]["record_count"]
        or tuple(dataset.manifest.instrument_universe) != tuple(deployment["dataset"]["instrument_universe"])
    ):
        raise ValueError("SHFE research dataset does not match the active deployment manifest")
    manifest_digest = dataset_manifest_sha256(dataset.manifest)
    master = frozen._master_secret()
    contract = canonical_sha256(
        {
            "source_uri": dataset.manifest.provenance.source_uri,
            "source_revision": dataset.manifest.provenance.source_revision,
            "license": "personal-non-commercial-research-no-redistribution",
            "governance_authorized_at": "2026-08-28",
        }
    )
    authority = DatasetAuthorizationAuthority(
        "grok-006.shfe-data-governance",
        frozen._key(master, "grok-006-shfe-data"),
        {manifest_digest: contract},
        frozenset({sha256_digest(b"MVP-R known synthetic denylist sentinel")}),
        frozenset({OFFICIAL_RESEARCH_SERIES_NORMALIZER}),
    )
    dataset_ref = authority.authorize(dataset, provider_contract_sha256=contract, records=records)
    config = frozen._validation_config()
    suite = _restricted_suite(dataset_ref, authority.authority_id)
    roster = frozen._load_roster()
    roster_items = tuple(item for item in roster["episodes"] if item["episode_id"] == episode_id)
    if len(roster_items) != 1 or not roster_items[0]["instrument"].startswith("SHFE."):
        raise ValueError("exactly one approved SHFE research episode is required")
    candidates = stratified_replay_candidates(
        records,
        cutoff_start=RecordedAt.parse("2026-03-01T00:00:00Z"),
        cutoff_end=RecordedAt.parse("2026-08-20T23:59:59Z"),
        candidates_per_cell=2,
    )
    roster_item = roster_items[0]
    key = (roster_item["instrument"], roster_item["stratum"], roster_item["market_cutoff"])
    candidate = next(
        (
            item
            for item in candidates
            if (item.instrument_id, item.stratum.value, item.market_cutoff.to_dict()["recorded_at"]) == key
        ),
        None,
    )
    if candidate is None:
        raise ValueError("registered SHFE episode is absent from governed records")
    selected = frozen._issue_one(candidate, roster_item, dataset_ref, authority, suite, config)
    return selected, frozen.TrustedResearchToolsPort(frozen._key(master, "grok-006-shfe-results")), config


def execute(episode_id: str) -> dict[str, object]:
    selected, authority, config = _issue_shfe_episode(episode_id)
    hypothesis = frozen._template_hypothesis(selected.contract, config)
    adapter = MvpR003ExperimentAdapter()
    plan = adapter.instantiate(selected.contract, hypothesis, config, code_ref=code_ref())
    result = adapter.execute_replay(
        plan=plan,
        episode=selected.view,
        window=selected.window,
        records=selected.records,
        market_state=selected.stratum,
        config=config,
        result_authority=authority,
        hypothesis=hypothesis,
    )
    verdict = frozen._deterministic_verdict(hypothesis, result)
    payload: dict[str, object] = {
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
        "promotion_allowed": False,
    }
    payload["content_sha256"] = canonical_sha256(payload)
    return payload


def candidate_validation_binding(payload: dict[str, object]) -> dict[str, str]:
    return validation_binding(payload)


def persist(payload: dict[str, object], database_url: str, candidate_id: str | None) -> None:
    baseline_ref = registered_baseline_ref(payload)
    if payload.get("tradable") is not False or payload.get("promotion_allowed") is not False:
        raise ValueError("research experiment cannot carry trading or promotion authority")
    if payload.get("result", {}).get("complete") is not True:
        raise ValueError("only completed deterministic experiments can be stored")
    binding = candidate_validation_binding(payload)
    if candidate_id is not None:
        candidate_id = str(UUID(candidate_id.removeprefix("lesson_candidate_")))
    engine = create_engine(database_url)
    try:
        with engine.begin() as connection:
            if candidate_id is not None:
                candidate = (
                    connection.execute(
                        text("""SELECT instrument,candidate FROM fao.grok_learning_lesson_candidate
                        WHERE candidate_id=:candidate"""),
                        {"candidate": candidate_id},
                    )
                    .mappings()
                    .one_or_none()
                )
                if candidate is None or _variety(candidate["instrument"]) != _variety(str(payload["instrument"])):
                    raise ValueError("experiment candidate must exist and match the research variety")
                try:
                    declared = json.loads(candidate["candidate"]["validation_plan"])
                except (KeyError, TypeError, ValueError) as exc:
                    raise ValueError("experiment candidate requires an explicit validation binding") from exc
                if declared != binding:
                    raise ValueError("experiment candidate validation binding does not match the result")
            connection.execute(
                text("""INSERT INTO fao.grok_learning_experiment
                    (content_sha256,research_episode_id,candidate_id,instrument,
                     dataset_manifest_sha256,source_code_ref,verdict,payload,recorded_at)
                    VALUES (:digest,:episode,:candidate,:instrument,:dataset,:code,:verdict,
                            CAST(:payload AS jsonb),:recorded_at)
                    ON CONFLICT (content_sha256) DO NOTHING"""),
                {
                    "digest": payload["content_sha256"],
                    "episode": payload["research_episode_id"],
                    "candidate": candidate_id,
                    "instrument": payload["instrument"],
                    "dataset": payload["dataset_manifest_sha256"],
                    "code": payload["source_code_ref"],
                    "verdict": payload["verdict"]["verdict"],
                    "payload": json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    "recorded_at": payload["recorded_at"],
                },
            )
            existing = connection.execute(
                text("SELECT payload,candidate_id FROM fao.grok_learning_experiment WHERE content_sha256=:digest"),
                {"digest": payload["content_sha256"]},
            ).one()
            stored_core = {key: value for key, value in existing.payload.items() if key != "recorded_at"}
            normalized_payload = json.loads(json.dumps(payload, ensure_ascii=False, sort_keys=True))
            submitted_core = {key: value for key, value in normalized_payload.items() if key != "recorded_at"}
            if (
                stored_core != submitted_core
                or (str(existing.candidate_id) if existing.candidate_id is not None else None) != candidate_id
            ):
                raise ValueError("experiment digest replay conflicts with stored artifact or candidate link")
            connection.execute(
                text("""INSERT INTO fao.grok_learning_strategy_baseline
                    (strategy_ref,experiment_sha256,hypothesis_ref,plan_ref,instrument,
                     dataset_manifest_sha256,source_code_ref,registered_at)
                    VALUES (:strategy,:experiment,:hypothesis,:plan,:instrument,:dataset,:code,:recorded_at)
                    ON CONFLICT (strategy_ref) DO NOTHING"""),
                {
                    "strategy": baseline_ref,
                    "experiment": payload["content_sha256"],
                    "hypothesis": binding["hypothesis_ref"],
                    "plan": binding["plan_ref"],
                    "instrument": payload["instrument"],
                    "dataset": payload["dataset_manifest_sha256"],
                    "code": payload["source_code_ref"],
                    "recorded_at": payload["recorded_at"],
                },
            )
            registered = (
                connection.execute(
                    text("""SELECT experiment_sha256,hypothesis_ref,plan_ref,instrument,
                    dataset_manifest_sha256,source_code_ref,state,activation_allowed
                    FROM fao.grok_learning_strategy_baseline WHERE strategy_ref=:strategy"""),
                    {"strategy": baseline_ref},
                )
                .mappings()
                .one()
            )
            if (
                registered["experiment_sha256"] != payload["content_sha256"]
                or registered["hypothesis_ref"] != binding["hypothesis_ref"]
                or registered["plan_ref"] != binding["plan_ref"]
                or registered["instrument"] != payload["instrument"]
                or registered["dataset_manifest_sha256"] != payload["dataset_manifest_sha256"]
                or registered["source_code_ref"] != payload["source_code_ref"]
                or registered["state"] != "REGISTERED_RESEARCH_ONLY"
                or registered["activation_allowed"] is not False
            ):
                raise ValueError("research baseline registration conflicts with sealed experiment")
    finally:
        engine.dispose()


def _freeze(value: object) -> object:
    if value is None or type(value) in {str, int, bool}:
        return value
    if type(value) in {list, tuple}:
        return tuple(_freeze(item) for item in value)
    if type(value) is dict:
        return {key: _freeze(item) for key, item in value.items()}
    raise ValueError("experiment artifact contains unsupported value")


def _variety(instrument: str) -> tuple[str, str]:
    match = re.fullmatch(r"(SHFE|CZCE)\.([A-Za-z]+)(?:\d+|\.DOMINANT_OI)", instrument)
    if match is None:
        raise ValueError("experiment instrument has unsupported identity")
    return match.group(1), match.group(2).upper()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode-id", default="r003-ag-uptrend")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--database-url")
    parser.add_argument("--candidate-id")
    args = parser.parse_args()
    payload = execute(args.episode_id)
    recorded_at = datetime.now(UTC).isoformat()
    if args.output.exists():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if previous.get("content_sha256") == payload["content_sha256"]:
            recorded_at = previous["recorded_at"]
    payload["recorded_at"] = recorded_at
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.database_url:
        persist(payload, args.database_url, args.candidate_id)
    print(
        json.dumps(
            {
                "output": str(args.output),
                "content_sha256": payload["content_sha256"],
                "verdict": payload["verdict"]["verdict"],
            }
        )
    )


if __name__ == "__main__":
    main()
