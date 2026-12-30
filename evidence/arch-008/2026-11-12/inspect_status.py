"""Read-only LH/I ARCH-008 status inspection; no provider or trading calls.

Run: .venv/bin/python evidence/arch-008/2026-11-12/inspect_status.py
Historical aggregates can be rerun; current account/position facts are snapshots.
"""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


QUERIES = {
    "account": "SELECT initial_cash,cash,realized_pnl,fees,daily_trading_date,updated_at FROM fao.grok_simulation_account",
    "orders": "SELECT instrument,source_ref,status,count(*) n,min(accepted_at) first_at,max(accepted_at) last_at FROM fao.grok_simulation_order GROUP BY 1,2,3 ORDER BY 1,2,3",
    "fills": "SELECT f.fill_id,f.order_id,f.instrument,f.direction,f.quantity,f.price,f.fee,f.filled_at,o.source_ref,o.request_key,o.producer_claim FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id) ORDER BY filled_at",
    "lots": "SELECT instrument,quantity,stop_price FROM fao.grok_simulation_lot",
    "intents": "SELECT outcome,reason,count(*) n FROM fao.arch_trade_intent GROUP BY 1,2",
    "learning": "SELECT (SELECT count(*) FROM fao.arch_learning_episode) reviewed,(SELECT count(*) FROM fao.arch_learning_freeze) frozen,(SELECT count(*) FROM fao.arch_learning_result) results,(SELECT count(*) FROM agent_shadow.full_plan_review) full_plan_reviews",
    "nov11_model_calls": "SELECT task_key,content->>'status' status,content->>'failure_code' failure_code,count(*) n,min(recorded_at) first_at,max(recorded_at) last_at FROM agent_shadow.expert_trace WHERE recorded_at>='2026-11-11T00:00:00+08:00' AND recorded_at<'2026-11-12T00:00:00+08:00' AND content->>'implementation_kind'='LLM_PROVIDER' GROUP BY 1,2,3 ORDER BY 1,2,3",
    "runs_by_trading_date": "SELECT trigger_payload->>'trading_date' trading_date,run_status,count(*) n FROM agent_checkpoint.v3_autonomy_workflow_run WHERE created_at>='2026-11-10T00:00:00+08:00' GROUP BY 1,2 ORDER BY 1,2",
    "nov11_artifacts": "SELECT content->>'failure_code' failure_code,content->>'review_only' review_only,count(*) n FROM agent_shadow.artifact WHERE recorded_at>='2026-11-11T00:00:00+08:00' AND recorded_at<'2026-11-12T00:00:00+08:00' AND kind='OPPORTUNITY_SCAN' GROUP BY 1,2 ORDER BY n DESC",
    "ledger": "SELECT entry_type,count(*) n,sum(amount) amount FROM fao.grok_simulation_ledger GROUP BY 1 ORDER BY 1",
    "reconciliation": "SELECT cash-initial_cash-realized_pnl+fees AS cash_difference,(SELECT count(*) FROM fao.grok_simulation_fill f WHERE NOT EXISTS(SELECT 1 FROM fao.grok_simulation_ledger l WHERE l.fill_id=f.fill_id)) AS fills_without_ledger FROM fao.grok_simulation_account",
}


def main():
    result = {
        "purpose": "READ_ONLY_STATUS_INSPECTION_NOT_FINAL_ACCEPTANCE",
        "active_scope": {
            "instruments": ["DCE.LH2701", "DCE.I2701"],
            "decision_scope": "main-lh-i-simulation",
            "authority": "User scope correction on 2026-11-12",
        },
        "timezone": "Asia/Shanghai",
        "requested_day_interpretation": "2026-11-11 daytime and following night; inspection after midnight on Nov12",
        "nov11_window": "2026-11-11T00:00:00+08:00/2026-11-12T00:00:00+08:00",
        "model": "NOT_EXPOSED",
        "reasoning_effort": "NOT_EXPOSED",
        "independent_acceptance": "NOT_PERFORMED",
        "tests": "Not run: read-only operational inspection, no behavior changed",
        "task_status": "IN_PROGRESS/PENDING; unchanged",
        "inspection_history": [
            "Initial read-only collection rolled back on an incorrect outbox column name (status); corrected to delivery_state before rerun. No business mutation occurred."
        ],
        "queries": QUERIES,
        "databases": {},
        "limits": [
            "Current state is a point-in-time snapshot, not continuous all-day invariant proof.",
            "Legacy pilot fills/reviews do not prove Main-originated trade/learning acceptance.",
            "Nov11 natural day differs from exchange trading_date; following night belongs to Nov12.",
            "ValueError root cause is not established by failure_code alone.",
            "This inspection does not observe the Bot UI or validate delivery of the separate summary routine.",
        ],
    }
    for database in ("fao_maint003_pilot",):
        engine = create_engine(f"postgresql+psycopg://qiu@/{database}?host=/tmp")
        try:
            with engine.connect() as connection:
                transaction = connection.begin()
                connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                data = {
                    "snapshot": dict(
                        connection.execute(
                            text(
                                "SELECT now() cutoff,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
                            )
                        )
                        .mappings()
                        .one()
                    ),
                    **{
                        key: [dict(row) for row in connection.execute(text(query)).mappings()]
                        for key, query in QUERIES.items()
                    },
                }
                if database.endswith("pilot"):
                    data["retained_main_execution_events"] = [
                        dict(row)
                        for row in connection.execute(
                            text(
                                "SELECT instrument,event_at,payload->'changes' changes FROM fao.maint004_market_evidence ORDER BY event_at"
                            )
                        ).mappings()
                    ]
                    data["latest_synthesis"] = [
                        dict(row)
                        for row in connection.execute(
                            text(
                                "SELECT run_id,recorded_at,content->'output'->>'decision' decision,content->'output'->>'summary' summary FROM agent_shadow.expert_trace WHERE task_key='main_synthesize' AND content->>'status'='COMPLETED' ORDER BY recorded_at DESC LIMIT 1"
                            )
                        ).mappings()
                    ]
                result["databases"][database] = data
                transaction.rollback()
        finally:
            engine.dispose()
    result["recorded_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
    target = Path(__file__).with_name("lh-i-status-inspection.json")
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n")
    print(target.resolve())


if __name__ == "__main__":
    main()
