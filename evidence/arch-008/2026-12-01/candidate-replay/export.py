"""Export the exact 58-run Main cohort from a read-only repeatable-read snapshot."""

import argparse
from pathlib import Path
import json
from sqlalchemy import create_engine, text

START = "2026-11-30T11:27:56+08:00"
CUTOFF = "2026-12-01T11:39:27.534824+08:00"

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("output", type=Path)
args = parser.parse_args()
assert args.output.resolve().is_relative_to(Path(".runtime").resolve())
config = json.loads(Path(".runtime/maint004/installed.json").read_text())
routing = json.loads(Path(".runtime/feishu-main/routing.json").read_text())
engine = create_engine(
    routing["source_database_url"],
    hide_parameters=True,
    connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
)
assert config["real_routing_enabled"] is False
assert config["account_id"] == routing["account_id"] and config["decision_scope"] == routing["decision_scope"]
params = dict(
    start=START,
    cutoff=CUTOFF,
    account=config["account_id"].removeprefix("simulation_account_"),
    typed=config["account_id"],
    scope=config["decision_scope"],
)
with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
    connection.execute(text("SET TRANSACTION READ ONLY"))
    runs = [
        dict(row)
        for row in connection.execute(
            text("""
        SELECT w.run_id::text,w.created_at,w.updated_at,w.run_status,w.trigger_origin,
               w.trigger_payload->>'instrument' AS instrument,
               p.content->'producer_claim'->>'config_version' AS config_version,
               p.content->'producer_claim'->>'generation' AS generation,
               a.content AS result,a.content_sha256 AS result_sha256,
               s.content AS snapshot,s.content_sha256 AS snapshot_sha256,
               o.outcome AS owner_outcome,o.reason AS actual_owner_reason,o.order_id::text AS order_id
        FROM agent_checkpoint.v3_autonomy_workflow_run w
        JOIN agent_shadow.expert_trace p ON p.run_id=w.run_id AND p.task_key='arch007:producer-claim'
        LEFT JOIN agent_shadow.artifact a ON a.run_id=w.run_id AND a.kind='OPPORTUNITY_SCAN'
        LEFT JOIN agent_shadow.artifact s ON s.run_id=w.run_id AND s.kind='SNAPSHOT'
        LEFT JOIN fao.arch_trade_intent o ON o.request_key='arch007:'||w.run_id::text
        WHERE w.created_at>=CAST(:start AS timestamptz) AND w.updated_at<=CAST(:cutoff AS timestamptz)
          AND w.trigger_origin IN ('SCHEDULE','MARKET') AND w.run_status IN ('COMPLETED','DEFERRED','FAILED')
          AND w.trigger_payload->>'decision_scope'=:scope AND w.trigger_payload->>'account_id' IN (:account,:typed)
          AND p.content->'producer_claim'->>'producer_id'='internal-main'
          AND p.content->'producer_claim'->>'account_id'=:account AND p.content->'producer_claim'->>'decision_scope'=:scope
        ORDER BY w.created_at,w.run_id
    """),
            params,
        ).mappings()
    ]
    exact = {r["run_id"]: r for r in runs}
    for row in runs:
        row["traces"] = []
    trace_query = text("""
        SELECT run_id::text,task_key,content,content_sha256,recorded_at
        FROM agent_shadow.expert_trace
        WHERE run_id=ANY(CAST(:runs AS uuid[])) AND task_key<>'arch007:producer-claim'
        ORDER BY recorded_at,task_key
    """)
    for row in connection.execute(trace_query, {"runs": list(exact)}).mappings():
        exact[row["run_id"]]["traces"].append(dict(row))
    account_result = dict(
        connection.execute(
            text("""
        SELECT count(*) FILTER (WHERE accepted_at>=CAST(:start AS timestamptz)
                                AND accepted_at<=CAST(:cutoff AS timestamptz)) AS new_orders
        FROM fao.grok_simulation_order WHERE account_id::text=:account
    """),
            params,
        )
        .mappings()
        .one()
    )
engine.dispose()
assert len(exact) == len(runs) == 58
assert {r["config_version"] for r in runs} == {config["config_version"]}
assert {r["generation"] for r in runs} == {"21"}
data = {
    "start": START,
    "cutoff": CUTOFF,
    "account_result": account_result,
    "execution_policy": json.loads(Path(config["execution_policy"]).read_text()),
    "runs": runs,
}
with args.output.open("x") as stream:
    json.dump(data, stream, ensure_ascii=False, default=str, sort_keys=True)
print("exported", len(runs), "runs and", sum(len(r["traces"]) for r in runs), "traces")
