"""Read Main outcomes and per-stage timing following the Dec 2 source release."""

from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path
import runpy

from sqlalchemy import create_engine, text


WORK = Path(".runtime/main-live-audit-20261202")
MANIFEST = WORK / "release-source/manifest.ready.json"
CONFIG = Path(".runtime/maint004/installed.json")
BASE = Path("evidence/arch-008/2026-12-01/candidate-proposal-fix/natural_readback.py")


def collect():
    manifest = json.loads(MANIFEST.read_text())
    config = json.loads(CONFIG.read_text())
    assert manifest["state"] == "REVIEWED_READY"
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert config["real_routing_enabled"] is False and config["binding_version"] == manifest["binding_version"]
    assert config["decision_scope"] == manifest["scope"] == "main-lh-i-simulation"
    assert config["config_version"] == manifest["closed_control"]["source_config_version"]
    assert set(config["instruments"]) == {"DCE.I2701", "DCE.LH2701"}
    params = dict(
        account=manifest["account_id"],
        typed_account=config["account_id"],
        scope=manifest["scope"],
        generation=manifest["generation"],
        config=config["config_version"],
        contracts=config["instruments"],
        request=manifest["resume_request"],
    )
    reference = runpy.run_path(str(BASE))
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=15000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            params["resume"] = c.execute(
                text("""
                SELECT processed_at FROM fao.grok_operator_command
                WHERE request_id = :request AND command = 'resume' AND status = 'COMPLETED'
            """),
                params,
            ).scalar_one()
            binding = dict(
                c.execute(
                    text("""
                SELECT state, generation, config_version FROM fao.arch_producer_binding
                WHERE account_id::text = :account AND decision_scope = :scope AND producer_id = 'internal-main'
            """),
                    params,
                )
                .mappings()
                .one()
            )
            assert binding["generation"] == params["generation"] and binding["config_version"] == params["config"]
            control = dict(
                c.execute(
                    text("""
                SELECT paused, stop_token IS NOT NULL AS fenced
                FROM fao.grok_operator_control WHERE singleton
            """)
                )
                .mappings()
                .one()
            )
            rows = reference["collect_rows"](c, params)
            graphs = {
                item["run_id"]: dict(item)
                for item in c.execute(
                    text("""
                    SELECT run_id::text, content ? 'stage_timing' AS has_timing,
                           content -> 'stage_timing' AS timing
                    FROM agent_shadow.artifact
                    WHERE kind = 'OPPORTUNITY_SCAN' AND run_id = ANY(CAST(:runs AS uuid[]))
                """),
                    {"runs": [row["run_id"] for row in rows]},
                ).mappings()
            }
    finally:
        engine.dispose()

    terminal = [row for row in rows if row["run_status"] in reference["TERMINAL"]]
    return dict(
        observed_at=datetime.now(UTC),
        resume=params["resume"],
        binding=binding,
        control=control,
        read_only=True,
        natural_runs=len(rows),
        terminal_runs=len(terminal),
        results=Counter(row["deepest_stage"] for row in rows),
        terminal_by_instrument=Counter(row["instrument"] for row in terminal),
        graph_artifacts=len(graphs),
        graphs_with_timing=sum(item["has_timing"] for item in graphs.values()),
        candidates=sum(row["candidate_ready"] for row in rows),
        owner_intents=sum(row["owner_intent"] for row in rows),
        simulated_orders=sum(row["order_created"] for row in rows),
        simulated_fills=sum(row["fill_count"] for row in rows),
        recent_runs=[
            dict(
                instrument=row["instrument"],
                trigger_origin=row["trigger_origin"],
                scheduled_for=row["scheduled_for"],
                run_id=row["run_id"],
                stage=row["deepest_stage"],
                data_status=row["data_status"],
                quote_window_samples=row["quote_window_samples"],
                decision=row["decision"],
                failure_code=row["failure_code"],
                timing=graphs.get(row["run_id"], {}).get("timing"),
            )
            for row in rows[-12:]
        ],
    )


if __name__ == "__main__":
    print(json.dumps(collect(), indent=2, default=str))
