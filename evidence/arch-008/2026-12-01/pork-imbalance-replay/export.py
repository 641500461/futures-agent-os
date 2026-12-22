"""Export recorded pork snapshots and compact quote inputs by exact Main scope."""

import argparse
from pathlib import Path
import json

from sqlalchemy import create_engine, text

from futures_agent_os.learning_review.arch_learning import digest

ROOT = Path("evidence/arch-008/2026-11-12/lh-i-learning/research-durable-artifacts.json")
INSTRUMENT = "DCE.LH2701"
END = "2026-12-01T16:52:00+08:00"
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("output", type=Path)
args = parser.parse_args()
assert args.output.resolve().is_relative_to(Path(".runtime").resolve())
records = json.loads(ROOT.read_text())
(freeze,) = [
    record["payload"]["artifact"]
    for record in records
    if record["actual_contract"] == INSTRUMENT and record["payload"]["mode"] == "LH_I_RESEARCH_FREEZE"
]
assert digest({k: v for k, v in freeze.items() if k != "freeze_sha256"}) == freeze["freeze_sha256"]
routing = json.loads(Path(".runtime/feishu-main/routing.json").read_text())
assert routing["account_id"] == freeze["account_id"] and routing["decision_scope"] == freeze["decision_scope"]
engine = create_engine(
    routing["source_database_url"],
    hide_parameters=True,
    connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
)
params = dict(
    start=freeze["frozen_at"],
    end=END,
    scope=freeze["decision_scope"],
    typed=freeze["account_id"],
    account=freeze["account_id"].removeprefix("simulation_account_"),
    instrument=INSTRUMENT,
)
with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
    conn.execute(text("SET TRANSACTION READ ONLY"))
    rows = [
        dict(row)
        for row in conn.execute(
            text("""
        SELECT w.run_id::text, w.created_at, w.updated_at,
               s.content_sha256 AS snapshot_sha256,
               s.content->>'snapshot_at' AS snapshot_at,
               s.content->>'phase_start' AS phase_start, s.content->>'phase_end' AS phase_end,
               s.content->>'trading_date' AS trading_date, s.content->>'session' AS session,
               s.content->>'calendar_source_ref' AS calendar_source_ref,
               s.content->>'source' AS snapshot_source, s.content->>'quality_level' AS quality,
               s.content->>'expired' AS expired,
               s.content->'quote_records' AS quote_records,
               s.content->'research_quote_window' AS quote_window,
               s.content->'proposal_reference_inputs'->'governed_simulation'->'rule_binding' AS governed_rule
          FROM agent_checkpoint.v3_autonomy_workflow_run w
          LEFT JOIN agent_shadow.artifact s ON s.run_id=w.run_id AND s.kind='SNAPSHOT'
         WHERE w.created_at >= CAST(:start AS timestamptz) AND w.updated_at <= CAST(:end AS timestamptz)
           AND w.trigger_origin='SCHEDULE' AND w.run_status IN ('COMPLETED','DEFERRED','FAILED')
           AND w.trigger_payload->>'instrument'=:instrument
           AND w.trigger_payload->>'account_id' IN (:account,:typed)
           AND w.trigger_payload->>'decision_scope'=:scope
           AND EXISTS (
               SELECT 1 FROM agent_shadow.expert_trace t
                WHERE t.run_id=w.run_id AND t.task_key='arch007:producer-claim'
                  AND t.content->'producer_claim'->>'producer_id'='internal-main'
                  AND t.content->'producer_claim'->>'account_id'=:account
                  AND t.content->'producer_claim'->>'decision_scope'=:scope)
      ORDER BY w.created_at, w.run_id
    """),
            params,
        ).mappings()
    ]
engine.dispose()
with args.output.open("x") as output:
    json.dump({"freeze": freeze, "as_of": END, "runs": rows}, output, ensure_ascii=False, default=str)
print("Archived runs:", len(rows), "with snapshots:", sum(r["snapshot_at"] is not None for r in rows))
