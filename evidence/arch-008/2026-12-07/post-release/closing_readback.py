"""Recompute the post-release Main and simulator counts at a chosen fixed cutoff."""

from argparse import ArgumentParser
from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path
import runpy
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


RELEASE = Path(".runtime/main-combined-release-20261204/main/manifest.ready.json")
COLLECT = Path("evidence/arch-008/2026-12-01/candidate-proposal-fix/natural_readback.py")
LOCAL = ZoneInfo("Asia/Shanghai")


def summarize(rows):
    strategy_calls = [call for r in rows for call in r["traces"] if call["role"] == "strategy"]
    return {
        "runs": len(rows),
        "stages": Counter(r["deepest_stage"] for r in rows),
        "data_qualified": sum(r["data_status"] == "DATA_SUFFICIENT" for r in rows),
        "strategy_calls": len(strategy_calls),
        "strategy_status": Counter(c["status"] for c in strategy_calls),
        "strategy_decisions": Counter(c["decision"] for c in strategy_calls if c["decision"] is not None),
        "candidates": sum(r["candidate_ready"] for r in rows),
        "owner_intents": sum(r["owner_intent"] for r in rows),
        "simulated_orders": sum(r["order_created"] for r in rows),
        "simulated_fills": sum(r["fill_count"] for r in rows),
    }


def readback(cutoff):
    assert cutoff.tzinfo is not None and cutoff <= datetime.now(UTC)
    m = json.loads(RELEASE.read_text())
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert m["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert m["scope"] == cfg["decision_scope"] == "main-lh-i-simulation"
    assert cfg["binding_version"] == m["binding_version"] == 13 and not cfg["real_routing_enabled"]
    assert set(cfg["instruments"]) == {"DCE.LH2701", "DCE.I2701"}
    existing = runpy.run_path(str(COLLECT))
    engine = create_engine(
        m["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=12000"},
    )
    args = {
        "request": m["resume_request"],
        "account": m["account_id"],
        "scope": m["scope"],
        "typed_account": cfg["account_id"],
        "generation": m["generation"],
        "config": cfg["config_version"],
        "contracts": cfg["instruments"],
        "cutoff": cutoff,
    }
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            args["resume"] = c.execute(
                text("""
                SELECT processed_at FROM fao.grok_operator_command
                WHERE request_id=:request AND command='resume' AND status='COMPLETED'
            """),
                args,
            ).scalar_one()
            control = dict(
                c.execute(
                    text("""
                SELECT paused, stop_token IS NOT NULL AS fenced FROM fao.grok_operator_control WHERE singleton
            """)
                )
                .mappings()
                .one()
            )
            actor = dict(
                c.execute(
                    text("""
                SELECT state, generation, config_version FROM fao.arch_producer_binding
                WHERE account_id::text=:account AND decision_scope=:scope AND producer_id='internal-main'
            """),
                    args,
                )
                .mappings()
                .one()
            )
            assert actor["generation"] == m["generation"] and actor["config_version"] == cfg["config_version"]
            rows = [r for r in existing["collect_rows"](c, args) if r["created_at"] < cutoff]
            economics = dict(
                c.execute(
                    text("""
                SELECT (SELECT count(*) FROM fao.grok_simulation_order
                        WHERE account_id::text=:account AND instrument=ANY(CAST(:contracts AS text[]))
                          AND accepted_at>=:resume AND accepted_at<:cutoff) AS new_orders,
                       (SELECT count(*) FROM fao.grok_simulation_order
                        WHERE account_id::text=:account AND instrument=ANY(CAST(:contracts AS text[]))
                          AND status IN ('WORKING','PARTIALLY_FILLED')) AS working_orders,
                       (SELECT count(*) FROM fao.grok_simulation_lot) AS service_open_lots
            """),
                    args,
                )
                .mappings()
                .one()
            )
    finally:
        engine.dispose()
    terminal = [r for r in rows if r["run_status"] in existing["TERMINAL"] and r["updated_at"] < cutoff]
    return {
        "read_only": True,
        "canonical_resume": args["resume"],
        "fixed_cutoff": cutoff,
        "observed_at": datetime.now(LOCAL),
        "control_now": control,
        "producer_now": actor,
        "regular_runs": len(rows),
        "terminal_runs": len(terminal),
        "account_orders_and_exposure": economics,
        "overall": summarize(terminal),
        "by_contract": {k: summarize([r for r in terminal if r["instrument"] == k]) for k in cfg["instruments"]},
        "latest_terminal_slots": [
            {
                "schedule": r["scheduled_for"],
                "instrument": r["instrument"],
                "stage": r["deepest_stage"],
                "data": r["data_status"],
            }
            for r in terminal[-6:]
        ],
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", required=True)
    args = parser.parse_args()
    print(json.dumps(readback(datetime.fromisoformat(args.cutoff)), indent=2, default=str))
