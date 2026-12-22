"""One original-profile historical input compatibility probe, never trading.

ROOT runs explicitly:
 .venv/bin/python evidence/arch-008/2026-11-12/bot-feedback-repair/probe_research_window.py --instrument DCE.I2701 --output /absolute/evidence.json
Only fixed local pilot SELECTs in RR READ ONLY; no registry or database writes.
Does call the original qualified market_regime provider exactly once (<=120s).
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry, invoke, _ref, ref_id
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.contracts import ArtifactKind
from futures_agent_os.agent_orchestration.research_model_view import research_model_view
from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.shared_kernel import RecordedAt

ROOT = Path(__file__).resolve().parents[4]


def aware(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("timestamp must be aware")
    return result


def prepare(instrument):
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            db = dict(
                connection.execute(
                    text(
                        "SELECT now() cutoff,current_database() database,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
                    )
                )
                .mappings()
                .one()
            )
            assert db["database"] == "fao_maint003_pilot"
            rows = [
                dict(row)
                for row in connection.execute(
                    text("""SELECT run_id,recorded_at,content,content_sha256
 FROM agent_shadow.artifact WHERE kind='SNAPSHOT'
 AND content->>'instrument'=:instrument AND content->>'decision_scope'='main-lh-i-simulation'
 AND content->>'source'='qualified_ram_q4_bid_ask_quotes' AND recorded_at<=now()
 ORDER BY recorded_at DESC LIMIT 256"""),
                    {"instrument": instrument},
                ).mappings()
            ]
            transaction.rollback()
    finally:
        engine.dispose()
    if not rows:
        raise ValueError("NO_REAL_HISTORICAL_SNAPSHOT")
    original = rows[0]
    source = deepcopy(original["content"])
    cutoff = aware(source["snapshot_at"])
    start = aware(source["phase_start"])
    phase_keys = ("instrument", "decision_scope", "trading_date", "session", "phase_start", "phase_end")
    by_minute = {}
    provenance = []
    for item in reversed(rows):
        value = item["content"]
        stamp = aware(value["snapshot_at"])
        if any(value.get(key) != source.get(key) for key in phase_keys):
            continue
        if not cutoff - timedelta(minutes=16) <= stamp <= cutoff:
            continue
        for row in value.get("quote_records", []):
            as_of, event, available = (aware(row[key]) for key in ("as_of", "event_time", "available_time"))
            if not start <= event <= as_of <= stamp <= cutoff or available > as_of:
                continue
            if as_of - event > timedelta(seconds=30):
                continue
            minute = as_of.astimezone(UTC).replace(second=0, microsecond=0)
            if minute not in by_minute or aware(by_minute[minute]["as_of"]) <= as_of:
                by_minute[minute] = {**deepcopy(row), "sample_minute": minute.isoformat()}
                provenance.append(
                    {
                        "run_id": str(item["run_id"]),
                        "recorded_at": str(item["recorded_at"]),
                        "original_content_sha256": item["content_sha256"],
                    }
                )
    selected = sorted(by_minute)[-16:]
    records = [by_minute[minute] for minute in selected]
    gaps = sum(max(0, int((right - left).total_seconds() // 60) - 1) for left, right in zip(selected, selected[1:]))
    source["research_quote_window"] = {
        "schema_version": "arch008-live-quote-window/1",
        "records": records,
        "instrument": instrument,
        "trading_date": source["trading_date"],
        "session": source["session"],
        "window_start": records[0]["as_of"] if records else None,
        "window_end": records[-1]["as_of"] if records else None,
        "requested_cutoff": cutoff.isoformat(),
        "max_window_minutes": 16,
        "sampling": "LATEST_ACTUALLY_OBSERVED_ELIGIBLE_QUOTE_PER_UTC_MINUTE; current minute partial",
        "status": "WARMUP" if len(records) < 2 else "PARTIAL_WITH_GAPS" if gaps else "PARTIAL_SAMPLED_WINDOW",
        "missing_minute_buckets": gaps,
        "max_records": 16,
        "coverage": "HISTORICAL_SELECTED_CHECKPOINT_REPLAY; sparse retained decisions, not a live RAM capture",
        "complete_tick_path": False,
        "frozen_experiment_clock_satisfied": False,
        "is_trade_bar": False,
        "has_volume_or_open_interest": False,
        "execution_authority": False,
        "historical_quote_semantics": "Qualified at original as_of only; not current execution Q4 or complete opportunity/exit path",
    }
    source["compatibility_probe"] = {
        "mode": "HISTORICAL_COMPATIBILITY_PROBE",
        "natural_run": False,
        "execution_authority": False,
        "instruction": "Assess this supplied historical sampled sequence within the original market_regime mission. State observed sample count and limitations. This is input compatibility only, not a current market assessment or trading permission.",
        "original_snapshot_sha256": digest(original["content"]),
        "original_snapshot_at": original["content"]["snapshot_at"],
    }
    return source, db, provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instrument", choices=("DCE.LH2701", "DCE.I2701"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    source, database, provenance = prepare(args.instrument)
    cutoff = RecordedAt.from_datetime(aware(source["snapshot_at"]))
    reference = ref_id(_ref(ArtifactKind.MARKET_SNAPSHOT, source, cutoff))
    context = {
        "snapshot": research_model_view(source, full_snapshot_ref=reference),
        "source_ref": reference,
        "allowed_refs": [reference],
        "parent_run_id": "historical-window-compatibility-probe:" + digest(source),
        "as_of": cutoff.value.isoformat(),
        "expires_at": (cutoff.value + timedelta(minutes=5)).isoformat(),
    }
    registry = ExpertRegistry(ROOT / ".runtime/maint004/experts.json")
    profile, binding = registry.resolve("market_regime", source, datetime.now(UTC))
    assert profile.model == "gpt-6.1-sol" and profile.effort == "low"

    def transport(request):
        return dict(OfficialCodexAppServerTransport(codex_bin=request["runner_binary"])(request))

    receipt = invoke(profile, context, transport, profile_payload=binding["profile"], timeout_seconds=120)
    output = receipt.get("output") or {}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(
            {
                "purpose": "HISTORICAL_COMPATIBILITY_PROBE_ONLY_NOT_NATURAL_RUN_OR_QUALIFICATION_CHANGE",
                "database_snapshot": database,
                "source_checkpoint_provenance": provenance,
                "new_complete_snapshot_sha256": digest(source),
                "new_source_ref": reference,
                "sample_count": len(source["research_quote_window"]["records"]),
                "window_in_actual_model_input": receipt["input"]["snapshot"]["research_quote_window"]
                == source["research_quote_window"],
                "model_sequence_acknowledgement": {"classification": "REVIEW_OUTPUT_REQUIRED", "output": output},
                "status": receipt["status"],
                "failure_code": receipt.get("failure_code"),
                "receipt": receipt,
                "execution_authority": False,
                "registry_changed": False,
                "limits": [
                    "At most one original qualified profile provider call; no DB/registry/business mutations.",
                    "Observed usage is not proof of provider-enforced hard cap.",
                    "Sparse selected checkpoints do not simulate sixteen missing observations or prove live new-process consumption.",
                ],
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n"
    )
    print(args.output.resolve())


if __name__ == "__main__":
    main()
