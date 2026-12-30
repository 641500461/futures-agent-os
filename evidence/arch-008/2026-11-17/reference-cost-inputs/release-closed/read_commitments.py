"""Read only the two scoped 14:50 ordinary-run period commitments."""

from pathlib import Path
import json
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
plan = json.loads((HERE.parent / "release/plan.json").read_bytes())
with create_engine(plan["db_url"], hide_parameters=True).connect() as c, c.begin():
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    c.execute(text("SET LOCAL ROLE fao_agent_worker"))
    recorded = c.execute(text("SELECT clock_timestamp()")).scalar_one()
    rows = (
        c.execute(
            text("""
        SELECT r.run_id, r.created_at, r.trigger_origin,a.content_sha256, a.recorded_at,
          a.content->>'calendar_source_ref' product_source_ref, a.content->>'instrument' instrument,
          a.content->>'trading_date' trading_date, a.content->>'phase_end' phase_end,
          a.content->'quote_records'->0->>'event_time' observed_at,
          pc.content->'producer_claim' claim
        FROM agent_checkpoint.v3_autonomy_workflow_run r
        JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='SNAPSHOT'
        JOIN agent_shadow.expert_trace pc ON pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim'
        WHERE r.created_at >= '2026-11-17 14:50:00+08' AND r.created_at < '2026-11-17 14:52:00+08'
          AND r.trigger_origin IN ('MARKET','SCHEDULE')
          AND pc.content->'producer_claim'->>'account_id'=:account_id
          AND pc.content->'producer_claim'->>'decision_scope'=:scope
          AND pc.content->'producer_claim'->>'generation'='7'
          AND pc.content->'producer_claim'->>'producer_id'='internal-main'
          AND pc.content->'producer_claim'->>'config_version'=:config_version
        ORDER BY instrument
    """),
            plan,
        )
        .mappings()
        .all()
    )
    assert len(rows) == 2 and {r["instrument"] for r in rows} == {"DCE.LH2701", "DCE.I2701"}
    (HERE / "commitments.json").write_text(
        json.dumps({"read_at": str(recorded), "rows": [dict(r) for r in rows]}, indent=2, default=str) + "\n"
    )
