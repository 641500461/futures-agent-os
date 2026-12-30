"""Reproduce the read-only Dec 2–4 Main failure and decision counts."""

from argparse import ArgumentParser
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import runpy
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


BASE = Path("evidence/arch-008/2026-12-02/live-main-audit")
MANIFEST = Path(".runtime/main-live-audit-20261202/release-source/manifest.ready.json")
SHANGHAI = ZoneInfo("Asia/Shanghai")


def main(cutoff):
    config = json.loads(Path(".runtime/maint004/installed.json").read_text())
    m = json.loads(MANIFEST.read_text())
    assert m["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert m["scope"] == config["decision_scope"] == "main-lh-i-simulation"
    assert m["generation"] == 25 and config["binding_version"] == 13 and not config["real_routing_enabled"]
    existing = runpy.run_path(str(BASE / "after_release_readback.py"))
    getters = runpy.run_path(str(existing["BASE"]))
    diagnostic = runpy.run_path(str(BASE / "readback.py"))
    engine = create_engine(
        m["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=10000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            resume = connection.execute(
                text("""
                SELECT processed_at FROM fao.grok_operator_command
                WHERE request_id=:request AND command='resume' AND status='COMPLETED'
            """),
                {"request": m["resume_request"]},
            ).scalar_one()
            rows = [
                row
                for row in getters["collect_rows"](
                    connection,
                    dict(
                        account=m["account_id"],
                        typed_account=config["account_id"],
                        scope=m["scope"],
                        generation=m["generation"],
                        config=config["config_version"],
                        contracts=config["instruments"],
                        resume=resume,
                    ),
                )
                if row["updated_at"] < cutoff and row["run_status"] in getters["TERMINAL"]
            ]
            traces = [
                dict(row)
                for row in connection.execute(
                    text(diagnostic["QUERY"]),
                    {
                        "runs": [row["run_id"] for row in rows],
                    },
                ).mappings()
            ]
    finally:
        engine.dispose()

    by_run = {row["run_id"]: row for row in rows}
    role_failures = Counter(
        (row["task_key"], row["failure_code"], row["wait_stage"], row["provider_failure_code"])
        for row in traces
        if row["failure_code"]
    )
    recent_failures = []
    since = datetime(2026, 12, 4, 9, tzinfo=SHANGHAI)
    for trace in traces:
        row = by_run[trace["run_id"]]
        if not trace["failure_code"] or row["created_at"] < since:
            continue
        scheduled = diagnostic["local"](row["scheduled_for"])
        recent_failures.append(
            {
                "run_id": row["run_id"],
                "instrument": row["instrument"],
                "slot": scheduled.isoformat() if scheduled else None,
                "role": trace["task_key"],
                "failure": trace["failure_code"],
                "wait_stage": trace["wait_stage"],
                "provider_code": trace["provider_failure_code"],
                "allotted_s": trace["allotted_seconds"],
                "elapsed_s": diagnostic["seconds"](trace["finished_at"], trace["started_at"]),
                "samples": row["quote_window_samples"],
            }
        )
    print(
        json.dumps(
            {
                "read_only": True,
                "resume": resume,
                "cutoff_exclusive": cutoff,
                "terminal_runs": len(rows),
                "by_instrument": diagnostic["instrument_breakdown"](rows),
                "outcomes": Counter(row["deepest_stage"] for row in rows),
                "role_failures": [
                    dict(role=role, failure=failure, wait_stage=stage, provider_code=provider, count=count)
                    for (role, failure, stage, provider), count in role_failures.items()
                ],
                "dec4_failure_receipts": recent_failures,
            },
            default=str,
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", default="2026-12-04T14:21:00+08:00")
    main(datetime.fromisoformat(parser.parse_args().cutoff))
