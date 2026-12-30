"""Read-only check of live trigger sources and archived Main timing."""

import argparse
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_shadow_events import SourceEventReader


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for field in ("manifest", "frozen_runs", "output"):
        cli.add_argument(field, type=Path)
    paths = cli.parse_args()
    manifest = json.loads(paths.manifest.read_text())
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert manifest["scope"] == "main-lh-i-simulation"
    params = {
        "account": manifest["account_id"],
        "scope": manifest["scope"],
        "typed": "simulation_account_" + manifest["account_id"],
        "start": "2026-11-12T00:00:00+08:00",
        "end": "2026-12-01T15:00:00+08:00",
    }
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=15000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as db, db.begin():
            db.execute(text("SET TRANSACTION READ ONLY"))
            origin_counts = [
                dict(row)
                for row in db.execute(
                    text("""
SELECT trigger_origin,trigger_payload->>'instrument' AS instrument,run_status,count(*) AS run_rows
FROM agent_checkpoint.v3_autonomy_workflow_run
WHERE trigger_payload->>'decision_scope'=:scope
  AND trigger_payload->>'account_id' IN (:account,:typed)
  AND trigger_payload->>'instrument' IN ('DCE.LH2701','DCE.I2701')
  AND created_at>=CAST(:start AS timestamptz) AND created_at<CAST(:end AS timestamptz)
GROUP BY 1,2,3 ORDER BY 2,1,3
"""),
                    params,
                ).mappings()
            ]
            consumed = db.execute(
                text("""
SELECT count(*) FROM fao.grok_simulation_market_event
WHERE upper(instrument) IN ('DCE.LH2701','DCE.I2701')
  AND status='CONSUMED' AND processed_at>=CAST(:start AS timestamptz) AND processed_at<CAST(:end AS timestamptz)
"""),
                params,
            ).scalar_one()
            exposure = dict(
                db.execute(
                    text("""
SELECT (SELECT count(*) FROM fao.grok_simulation_lot WHERE account_id::text=:account) AS open_lots,
       (SELECT count(*) FROM fao.grok_simulation_order WHERE account_id::text=:account
          AND status IN ('WORKING','PARTIALLY_FILLED')) AS working_orders
"""),
                    params,
                )
                .mappings()
                .one()
            )
        cohort = json.loads(paths.frozen_runs.read_text())["runs"]
        latest = {
            instrument: max(
                (
                    run
                    for run in cohort
                    if run["instrument"] == instrument
                    and run["snapshot"]["source"] == "qualified_ram_q4_bid_ask_quotes"
                ),
                key=lambda run: datetime.fromisoformat(run["snapshot"]["snapshot_at"]),
            )
            for instrument in ("DCE.LH2701", "DCE.I2701")
        }
        reader = SourceEventReader(engine)
        recorded_snapshot_comparison = []
        for instrument, run in latest.items():
            observed = datetime.fromisoformat(run["snapshot"]["snapshot_at"])
            origins = [
                item.origin.value
                for item in reader.recent(instrument=instrument, account_id=params["account"], now=observed)
            ]
            assert "MARKET" not in origins
            recorded_snapshot_comparison.append(
                {
                    "instrument": instrument,
                    "run_id": run["run_id"],
                    "snapshot_at": observed.isoformat(),
                    "source": run["snapshot"]["source"],
                    "source_event_reader_origins_at_snapshot": origins,
                }
            )
    finally:
        engine.dispose()

    assert consumed == 0 and not any(row["trigger_origin"] == "MARKET" for row in origin_counts)
    assert len(cohort) == 58
    stages = {}
    for instrument in ("ALL", "DCE.LH2701", "DCE.I2701"):
        times = [
            (datetime.fromisoformat(run["updated_at"]) - datetime.fromisoformat(run["created_at"])).total_seconds()
            for run in cohort
            if instrument in ("ALL", run["instrument"])
            and any(
                item["task_key"] == "main_select" and item["content"].get("status") == "COMPLETED"
                for item in run["traces"]
            )
        ]
        stages[instrument] = {
            "completed_main_select_runs": len(times),
            "minimum_terminal_sec": min(times),
            "median_terminal_sec": median(times),
            "maximum_terminal_sec": max(times),
            "terminal_within_30_secs": sum(value <= 30 for value in times),
        }
    code = [
        "scripts/run_live_event_pilot.py",
        "src/futures_agent_os/adapters/live_pilot_simulation.py",
        "src/futures_agent_os/adapters/main_market_ingress.py",
        "src/futures_agent_os/agent_orchestration/internal_runtime.py",
        "src/futures_agent_os/agent_orchestration/arch_shadow_events.py",
    ]
    result = {
        "status": "READ_ONLY_TRIGGER_PROVENANCE",
        "observed_at": datetime.now(UTC).isoformat(),
        "production_writes": 0,
        "model_calls": 0,
        "archive_origin_counts": origin_counts,
        "archive_consumed_market_events": consumed,
        "current_exposure": exposure,
        "archived_quote_versus_owner_event": recorded_snapshot_comparison,
        "archive_completed_select_times": stages,
        "source_sha256": {path: sha256(Path(path).read_bytes()).hexdigest() for path in code},
        "frozen_runs_sha256": sha256(paths.frozen_runs.read_bytes()).hexdigest(),
        "mechanism": [
            "Installed Main ingress receives eligible quotes in memory on both flat and exposed accounts.",
            "Normal source schedule is each phase start plus multiples of 600 seconds.",
            "Live pilot invokes simulator market_event from quote ingest only with a pending order or position.",
            "Existing Market source trigger reads recently committed CONSUMED events only; account and system are separate.",
        ],
        "limits": [
            "Historical durations include terminal Main workflow, not a quote-to-send service metric for a positive candidate.",
            "Missing Market triggers does not demonstrate a qualifying strategy or justify persisting the quote stream.",
        ],
    }
    paths.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"market_event_rows": consumed, "exposure": exposure, "timing": stages}, ensure_ascii=False))


if __name__ == "__main__":
    main()
