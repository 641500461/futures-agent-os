"""Read Dec 2 night schedule and trusted recovery-event reach for iron in the active simulation."""

from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


MANIFEST = Path(".runtime/main-live-audit-20261202/release-source/manifest.ready.json")
LOCAL = ZoneInfo("Asia/Shanghai")
QUERY = text("""
SELECT w.run_id::text, w.trigger_origin, w.created_at, w.updated_at, w.run_status, w.current_stage,
  w.trigger_payload->>'scheduled_for' AS scheduled_for,
  w.trigger_payload->>'source_event_ref' AS source_event,
  w.trigger_payload->'event_facts'->>'reason' AS source_event_reason,
  s.content->>'snapshot_at' AS snapshot_at, s.content->>'expired' AS snapshot_expired,
  jsonb_array_length(s.content->'quote_records') AS primary_quote_count,
  s.content->'research_quote_window'->>'status' AS research_window,
  jsonb_array_length(s.content->'research_quote_window'->'records') AS research_samples,
  CASE WHEN jsonb_typeof(s.content->'research_quote_window'->'records')='array' THEN
    (SELECT max((r->>'as_of')::timestamptz) FROM jsonb_array_elements(s.content->'research_quote_window'->'records') r)
  END AS latest_research_quote_as_of,
  a.content->>'decision' AS decision, a.content->>'failure_code' AS graph_failure,
  a.content->'strategy_data_assessment'->>'status' AS strategy_data,
  a.content->'stage_timing' AS graph_timing,
  coalesce(a.content->>'candidate_ready'='true',false) AS candidate_ready,
  i.outcome AS owner_outcome, i.order_id::text
FROM agent_checkpoint.v3_autonomy_workflow_run w
LEFT JOIN agent_shadow.artifact s ON w.run_id=s.run_id AND s.kind='SNAPSHOT'
LEFT JOIN agent_shadow.artifact a ON w.run_id=a.run_id AND a.kind='OPPORTUNITY_SCAN'
LEFT JOIN fao.arch_trade_intent i ON i.request_key='arch007:'||w.run_id::text
WHERE w.trigger_payload->>'decision_scope'=:scope AND w.trigger_payload->>'account_id' IN (:account,:typed_account)
  AND w.trigger_payload->>'instrument'='DCE.I2701' AND w.created_at>='2026-12-02 20:55:00+08:00'
  AND w.trigger_idempotency_key LIKE 'arch002:%'
  AND (w.trigger_origin IN ('SCHEDULE','MARKET') OR
       (w.trigger_origin='SYSTEM' AND w.trigger_payload->>'source_event_ref' LIKE 'simulation-outage:%'))
ORDER BY w.created_at,w.run_id
""")


def collect():
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["scope"] == "main-lh-i-simulation"
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    args = dict(
        scope=manifest["scope"],
        account=manifest["account_id"],
        typed_account="simulation_account_" + manifest["account_id"],
    )
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=7000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            rows = [dict(row) for row in connection.execute(QUERY, args).mappings()]
    finally:
        engine.dispose()
    for row in rows:
        for key in ("scheduled_for", "snapshot_at", "created_at", "updated_at", "latest_research_quote_as_of"):
            stamp = row[key]
            if isinstance(stamp, str):
                stamp = datetime.fromisoformat(stamp)
            row[key] = stamp.astimezone(LOCAL).isoformat() if stamp is not None else None
    return dict(observed_at=datetime.now(LOCAL).isoformat(), read_only=True, rows=rows)


if __name__ == "__main__":
    print(json.dumps(collect(), ensure_ascii=False, indent=2))
