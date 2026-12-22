"""Isolated current-data research stage; no provider, tools or production writes."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import re
from pathlib import Path

from sqlalchemy import create_engine, text
from futures_agent_os.adapters.tqsdk_research_bars import publish_research_bars, validate_grant
from futures_agent_os.reference_market_data import (
    DatasetLayer,
    LocalFileDataStore,
    dataset_manifest_sha256,
    SessionPhase,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from futures_agent_os.research_experiment.current_ag_daily import (
    build_current_daily_dataset,
    issue_current_daily_episode,
    NORMALIZER,
    CURRENT_POLICY,
    CURRENT_CRITERIA,
    CURRENT_SCOPE,
)
from futures_agent_os.research_experiment.mvp_validation import DatasetAuthorizationAuthority
from futures_agent_os.learning_review.arch_learning import normalized
from capture_tqsdk_research_bars import load_contract_calendar
from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument
import run_grok_learning_experiment as governed


def stage(engine, refs, output_root):
    if not re.fullmatch(r"fao_arch008_current_stage_[0-9]{8}_[a-z0-9_]+", engine.url.database or ""):
        raise ValueError("EXPLICIT_ISOLATED_CURRENT_RESEARCH_DATABASE_REQUIRED")
    repository = Path(__file__).resolve().parents[1]
    root = Path(refs["root"]).resolve()
    if not root.is_relative_to(repository) or not output_root.resolve().is_relative_to(repository):
        raise ValueError("REPOSITORY_OWNED_SOURCE_AND_STAGE_REQUIRED")
    dataset = LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(EntityId.parse(refs["normalized_dataset_id"]))
    if (
        dataset_manifest_sha256(dataset.manifest) != refs["normalized_manifest_sha256"]
        or dataset.manifest.content_hash != refs["normalized_content_hash"]
    ):
        raise ValueError("EXACT_VERIFIED_NATIVE_SOURCE_MANIFEST_REQUIRED")
    if len(dataset.manifest.instrument_universe) != 1:
        raise ValueError("EXACT_SINGLE_CONTRACT_SOURCE_REQUIRED")
    instrument_id = dataset.manifest.instrument_universe[0]
    instrument = parse_instrument(instrument_id)
    if refs["strategy_ref"] != "grok-bot-discretionary-v1" or not refs["decision_scope"].strip():
        raise ValueError("EXPLICIT_APPROVED_RESEARCH_ATTRIBUTION_REQUIRED")
    grant = json.loads(Path(refs["grant_path"]).read_text())
    if (
        validate_grant(grant, datetime.now(UTC), instrument=instrument_id) != refs["grant_sha256"]
        or "BACKTEST" not in grant["allowed_uses"]
    ):
        raise ValueError("EXACT_CURRENT_BACKTEST_GRANT_REQUIRED")
    with engine.begin() as c:
        publish_research_bars(c, root, dataset.manifest)
    with engine.connect() as c:
        with c.begin():
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            boundary = c.execute(text("SELECT clock_timestamp(),pg_current_snapshot()::text")).one()
            as_of = RecordedAt.from_datetime(boundary[0])
            calendar = load_contract_calendar(
                Path(refs["calendar_path"]), refs["calendar_sha256"], as_of.value, instrument=instrument_id
            )
            ends = [
                max(
                    phase.ends_at.value
                    for session in schedule.sessions
                    for phase in session.phases
                    if phase.phase is SessionPhase.CONTINUOUS
                )
                for schedule in calendar.schedules
                if schedule.variety.reference_id == instrument.variety.reference_id
                and schedule.provenance.is_visible_at(as_of)
            ]
            latest = max(end for end in ends if end < as_of.value)
            target_close = min(end for end in ends if end > as_of.value)
            target_schedule = next(
                schedule
                for schedule in calendar.schedules
                if schedule.variety.reference_id == instrument.variety.reference_id
                and any(
                    phase.ends_at.value == target_close for session in schedule.sessions for phase in session.phases
                )
            )
            horizon = {
                "last_completed_close": latest.isoformat(),
                "target_close": target_close.isoformat(),
                "target_trading_date": str(target_schedule.trading_date.value),
                "calendar_sha256": refs["calendar_sha256"],
                "as_of": as_of.to_dict()["recorded_at"],
            }
            source = build_current_daily_dataset(
                c,
                root,
                instrument=instrument_id,
                as_of=as_of,
                latest_closed_at=RecordedAt.from_datetime(latest),
                calendar_ref="research-calendar:" + refs["calendar_sha256"],
            )
    config = governed.frozen._validation_config()
    manifest_hash = dataset_manifest_sha256(source.dataset.manifest)
    # New authority identity/key namespace and approved native normalizer. The
    # source-use record above supplies permission; no old official-data approval.
    authority = DatasetAuthorizationAuthority(
        "arch008.current-tq-ag-daily",
        governed.frozen._key(governed.frozen._master_secret(), "arch008-current-tq-daily-data"),
        {manifest_hash: refs["grant_sha256"]},
        frozenset({"sha256:" + "0" * 64}),
        frozenset({NORMALIZER}),
    )
    episode = issue_current_daily_episode(
        source,
        authority=authority,
        provider_contract_sha256=refs["grant_sha256"],
        config=config,
        cost_assumption_ref="cost:registered-v1-validation-scenario:" + config.content_sha256,
        rule_ref="research-rule:exact-" + instrument_id + "-D1:" + refs["calendar_sha256"],
        advisory_horizon=horizon,
    )
    LocalFileDataStore(output_root / "derived", DatasetLayer.NORMALIZED_PIT).put(source.dataset)
    return normalized(
        {
            "schema_version": "arch008-current-research-stage/1",
            "scope": "NON_EVALUATION_RETROSPECTIVE_RESEARCH_ONLY",
            "database": engine.url.database,
            "snapshot_cutoff": as_of.to_dict()["recorded_at"],
            "mvcc_snapshot": boundary[1],
            "source_refs": refs,
            "derived_manifest_sha256": manifest_hash,
            "derived_dataset_id": str(source.dataset.manifest.dataset_id),
            "derived_root": str((output_root / "derived").resolve()),
            "episode": episode.contract.to_dict(),
            "data_authorization": episode.data_authorization,
            "validation_config": config.to_dict(),
            "criterion_policy": CURRENT_POLICY,
            "criterion_parameters": dict(CURRENT_CRITERIA),
            "verdict_scope": CURRENT_SCOPE,
            "latest_completed_daily_close": latest.isoformat(),
            "advisory_horizon": horizon,
            "record_count": len(source.records),
            "model_called": False,
            "experiment_executed": False,
            "production_mutations": False,
            "source_published_to_isolated_sql": True,
            "strategy_ref": "grok-bot-discretionary-v1",
            "strategy_version": "grok-bot-discretionary-v1",
            "decision_scope": refs["decision_scope"],
            "horizon": "daily-close",
        }
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--database-url", required=True)
    p.add_argument("--verified-source-refs", required=True, type=Path)
    p.add_argument("--output-root", required=True, type=Path)
    args = p.parse_args()
    target = args.output_root / "stage.json"
    if target.exists():
        raise ValueError("NEW_STAGE_OUTPUT_REQUIRED")
    engine = create_engine(args.database_url)
    try:
        record = stage(engine, json.loads(args.verified_source_refs.read_text()), args.output_root)
    finally:
        engine.dispose()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
