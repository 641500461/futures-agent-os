"""Read-only LH/I research diagnosis; run from repository root with .venv/bin/python.

Only the fixed local pilot DB is read. No credentials, provider requests, service
operations, quote collection or business mutations. Emits sanitized JSON stdout.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine, text

SCOPE = "main-lh-i-simulation"
START = "2026-11-12T13:30:00+08:00"
ROOT = Path(__file__).resolve().parents[4]
SOURCES = (
    "src/futures_agent_os/adapters/main_market_ingress.py",
    "scripts/run_live_event_pilot.py",
    "src/futures_agent_os/adapters/internal_deployment.py",
    "src/futures_agent_os/research_experiment/lh_i_followup.py",
    "src/futures_agent_os/learning_review/lh_i_followup_inputs.py",
)
RUNS = """WITH scoped AS (SELECT run_id,trigger_payload->>'instrument' instrument
FROM agent_checkpoint.v3_autonomy_workflow_run WHERE trigger_payload->>'decision_scope'=:scope
AND trigger_payload->>'instrument' IN ('DCE.LH2701','DCE.I2701') AND created_at>=CAST(:start AS timestamptz)) """
QUERIES = {
    "ledger_by_instrument": """SELECT f.instrument,l.entry_type,sum(l.amount) amount
 FROM fao.grok_simulation_ledger l JOIN fao.grok_simulation_fill f ON f.fill_id=l.fill_id
 WHERE f.instrument IN ('DCE.LH2701','DCE.I2701') GROUP BY 1,2 ORDER BY 1,2""",
    "original_followup_main": """SELECT run_id,recorded_at,content->'output' output
 FROM agent_shadow.expert_trace WHERE task_key='post_trade_main'
 AND recorded_at>='2026-11-12T01:30:00+08:00' AND recorded_at<'2026-11-12T01:31:00+08:00'
 ORDER BY recorded_at""",
    "afternoon_provider_calls": RUNS
    + """SELECT s.instrument,t.task_key,t.content->>'status' status,
 t.content->>'failure_code' failure_code,count(*) n,min(t.recorded_at) first_at,max(t.recorded_at) last_at
 FROM agent_shadow.expert_trace t JOIN scoped s USING(run_id)
 WHERE t.content->>'implementation_kind'='LLM_PROVIDER' GROUP BY 1,2,3,4 ORDER BY 1,2,3,4""",
    "afternoon_snapshots": RUNS
    + """SELECT s.instrument,a.content->>'source' source,
 jsonb_array_length(a.content->'quote_records') quote_records,count(*) n,
 min(a.recorded_at) first_at,max(a.recorded_at) last_at
 FROM agent_shadow.artifact a JOIN scoped s USING(run_id) WHERE a.kind='SNAPSHOT'
 GROUP BY 1,2,3 ORDER BY 1,2,3""",
    "afternoon_scan_outcomes": RUNS
    + """SELECT s.instrument,a.content->>'failure_code' failure_code,
 a.content->'internal_runtime'->>'reason' owner_reason,count(*) n FROM agent_shadow.artifact a
 JOIN scoped s USING(run_id) WHERE a.kind='OPPORTUNITY_SCAN' GROUP BY 1,2,3 ORDER BY 1,2,3""",
    "latest_successful_synthesis": RUNS
    + """SELECT DISTINCT ON(s.instrument) s.instrument,t.run_id,t.recorded_at,
 t.content->>'status' provider_status,t.content->'output'->>'decision' decision,
 t.content->'output'->>'summary' summary,t.content->'output'->'unknowns' unknowns
 FROM agent_shadow.expert_trace t JOIN scoped s USING(run_id) WHERE t.task_key='main_synthesize'
 AND t.content->>'status'='COMPLETED' ORDER BY s.instrument,t.recorded_at DESC""",
    "followup_events": """SELECT actual_contract instrument,event_id,event_at,payload->>'mode' mode,
 payload->'artifact'->>'status' status,payload->'artifact'->>'verdict' verdict,
 payload->'artifact'->'data_gaps' data_gaps,payload->'artifact'->>'tested_future_opportunities' tested_future_opportunities,
 payload->'artifact'->>'strategy_backtest_completed' strategy_backtest_completed,
 payload->'artifact'->>'activation_allowed' activation_allowed
 FROM fao.maint003_event_evidence WHERE actual_contract IN ('DCE.LH2701','DCE.I2701')
 AND payload->>'mode' IN ('LH_I_RESEARCH_FREEZE','LH_I_RESEARCH_COVERAGE_RESULT') ORDER BY event_at,event_id""",
}


def inspect():
    output = {
        "database": "fao_maint003_pilot",
        "scope": SCOPE,
        "instruments": ["DCE.LH2701", "DCE.I2701"],
        "afternoon_start": START,
        "model": "GPT-6.1 Sol",
        "reasoning_effort": "medium",
        "provider_metadata": "NOT_EXPOSED",
        "operations": "SELECT_ONLY_RR_READ_ONLY_ROLLBACK",
        "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in SOURCES},
    }
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    try:
        with engine.connect() as connection:
            transaction = connection.begin()
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            output["snapshot"] = dict(
                connection.execute(
                    text(
                        "SELECT now() cutoff,current_database() database,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
                    )
                )
                .mappings()
                .one()
            )
            assert output["snapshot"]["database"] == "fao_maint003_pilot"
            for name, query in QUERIES.items():
                output[name] = [
                    dict(row) for row in connection.execute(text(query), {"scope": SCOPE, "start": START}).mappings()
                ]
            transaction.rollback()
    finally:
        engine.dispose()
    return output


if __name__ == "__main__":
    print(json.dumps(inspect(), ensure_ascii=False, indent=2, default=str))
