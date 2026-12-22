"""Read-only closure candidate; --apply only preserves a new evidence JSON file."""

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[5]
HERE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--output", type=Path, default=HERE / "closed-window-candidate.json")
    a = p.parse_args()
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    result = {
        "boundary": "CLOSED_INSTALL_WINDOW_ONLY_NOT_EXECUTION_READINESS_OR_FUTURE_CALENDAR",
        "source_templates": {},
        "latest_actual_snapshots": [],
    }
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    try:
        with engine.connect() as c:
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            c.execute(text("SET LOCAL statement_timeout='10s'"))
            result["snapshot"] = dict(
                c.execute(
                    text(
                        "SELECT transaction_timestamp() cutoff, "
                        "current_setting('transaction_read_only') read_only, "
                        "current_setting('transaction_isolation') isolation"
                    )
                )
                .mappings()
                .one()
            )
            for instrument in cfg["instruments"]:
                row = dict(
                    c.execute(
                        text("""SELECT a.run_id,a.recorded_at,a.content_sha256,
                    a.content->>'instrument' instrument,a.content->>'snapshot_at' snapshot_at,
                    a.content->>'phase_start' phase_start,a.content->>'phase_end' phase_end,
                    a.content->>'source' source FROM agent_shadow.artifact a
                    JOIN agent_shadow.expert_trace pc ON pc.run_id=a.run_id
                    AND pc.task_key='arch007:producer-claim'
                    WHERE a.kind='SNAPSHOT' AND a.content->>'instrument'=:instrument
                      AND a.content->>'account_id' IN (:account,:typed)
                      AND a.content->>'decision_scope'=:scope
                      AND a.content->>'source'='qualified_ram_q4_bid_ask_quotes'
                      AND pc.content->'producer_claim'->>'config_version'=:config
                      AND pc.content->'producer_claim'->>'generation'='3'
                      AND pc.content->'producer_claim'->>'producer_id'='internal-main'
                    ORDER BY a.recorded_at DESC LIMIT 1"""),
                        dict(
                            instrument=instrument,
                            account=cfg["account_id"].removeprefix("simulation_account_"),
                            typed=cfg["account_id"],
                            scope=cfg["decision_scope"],
                            config=cfg["config_version"],
                        ),
                    )
                    .mappings()
                    .one()
                )
                result["latest_actual_snapshots"].append(row)
    finally:
        engine.dispose()
    cutoff = result["snapshot"]["cutoff"]
    for instrument in cfg["instruments"]:
        path = ROOT / f".runtime/maint003/seed-{instrument}.json"
        data = json.loads(path.read_text())
        result["source_templates"][instrument] = {
            "file": str(path.relative_to(ROOT)),
            "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            **{
                key: data[key]
                for key in ("actual_contract", "source_time", "acquired_at", "source_ref", "trading_time")
            },
            "limitation": "Historical Nov11 provider session template; no future dated release or trading authority.",
        }
    local = cutoff.astimezone(ZoneInfo("Asia/Shanghai"))
    assert local.date().isoformat() == "2026-11-12" and 15 <= local.hour < 21, "WINDOW_REEVALUATION_REQUIRED"
    for row in result["latest_actual_snapshots"]:
        assert datetime.fromisoformat(row["phase_end"]) < cutoff
        assert datetime.fromisoformat(row["phase_end"]).astimezone(ZoneInfo("Asia/Shanghai")).date() == local.date()
    result["assessment"] = "NOV12_DAY_PHASE_ENDED_BEFORE_I_NIGHT_TEMPLATE"
    result["pending"] = "Actual next fresh source/calendar and natural judgments; execution READY unproven."
    print(json.dumps(result, indent=2, default=str))
    if a.apply:
        with a.output.open("x") as stream:
            stream.write(json.dumps(result, indent=2, default=str) + "\n")


if __name__ == "__main__":
    main()
