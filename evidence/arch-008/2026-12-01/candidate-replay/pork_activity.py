"""Count exact internal Main activity for the local pork simulation, read-only."""

from pathlib import Path
import json

from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
START = "2026-11-01T00:00:00+08:00"
END = "2026-12-01T16:52:00+08:00"
PRODUCT = "DCE.LH2701"

routing = json.loads(Path(".runtime/feishu-main/routing.json").read_text())
params = dict(
    start=START,
    end=END,
    scope=routing["decision_scope"],
    typed=routing["account_id"],
    account=routing["account_id"].removeprefix("simulation_account_"),
    instrument=PRODUCT,
)
engine = create_engine(
    routing["source_database_url"],
    hide_parameters=True,
    connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
)
with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
    conn.execute(text("SET TRANSACTION READ ONLY"))
    report = dict(
        conn.execute(
            text("""
        WITH runs AS (
            SELECT w.run_id, w.created_at, w.trigger_origin
              FROM agent_checkpoint.v3_autonomy_workflow_run w
             WHERE w.created_at >= CAST(:start AS timestamptz) AND w.updated_at <= CAST(:end AS timestamptz)
               AND w.trigger_origin IN ('SCHEDULE','MARKET') AND w.run_status IN ('COMPLETED','DEFERRED','FAILED')
               AND w.trigger_payload->>'instrument'=:instrument
               AND w.trigger_payload->>'account_id' IN (:account,:typed) AND w.trigger_payload->>'decision_scope'=:scope
               AND EXISTS (
                   SELECT 1 FROM agent_shadow.expert_trace t WHERE t.run_id=w.run_id AND t.task_key='arch007:producer-claim'
                     AND t.content->'producer_claim'->>'producer_id'='internal-main'
                     AND t.content->'producer_claim'->>'account_id'=:account
                     AND t.content->'producer_claim'->>'decision_scope'=:scope)
        )
        SELECT count(*) AS terminal_runs,
               count(*) FILTER (WHERE w.trigger_origin='SCHEDULE') AS schedule_runs,
               count(*) FILTER (WHERE w.trigger_origin='MARKET') AS market_runs,
               count(DISTINCT timezone('Asia/Shanghai',w.created_at)::date) AS civil_dates_with_runs,
               min(w.created_at) AS first, max(w.created_at) AS last,
               count(*) FILTER (WHERE a.content->>'candidate_ready'='true') AS ready,
               count(*) FILTER (WHERE i.request_key IS NOT NULL) AS owner_intents,
               count(*) FILTER (WHERE i.order_id IS NOT NULL) AS owner_orders
          FROM runs w
          LEFT JOIN agent_shadow.artifact a ON a.run_id=w.run_id AND a.kind='OPPORTUNITY_SCAN'
          LEFT JOIN fao.arch_trade_intent i ON i.request_key='arch007:'||w.run_id::text
    """),
            params,
        )
        .mappings()
        .one()
    )
    prior = dict(
        conn.execute(
            text("""
        SELECT count(*) AS account_orders,
               count(*) FILTER (WHERE producer_claim->>'producer_id'='internal-main') AS main_orders,
               max(accepted_at) AS latest_account_order
        FROM fao.grok_simulation_order
        WHERE account_id::text=:account AND instrument=:instrument
          AND accepted_at BETWEEN CAST(:start AS timestamptz) AND CAST(:end AS timestamptz)
    """),
            params,
        )
        .mappings()
        .one()
    )
engine.dispose()
data = {"start": START, "end": END, "instrument": PRODUCT, "main": report, "simulation_account": prior}
(HERE / "pork-activity.json").write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")
print(json.dumps(data, ensure_ascii=False, default=str))
