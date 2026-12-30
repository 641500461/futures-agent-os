"""Read-only aggregate check for Dec 15. No private sessions or message bodies exported.

The optional logs query returns counts only for ephemeral project workers. Local
logs rotate. The PostgreSQL facts remain independently reproducible after rotation.
"""

from __future__ import annotations

from datetime import datetime
from collections import Counter
from pathlib import Path
import json
import sqlite3
import argparse
from sqlalchemy import create_engine, text

START = "2026-12-15T20:55:00+08:00"
END = "2026-12-15T23:00:00+08:00"
PROBE_START = "2026-12-15T23:18:16+08:00"
PROBE_END = "2026-12-15T23:19:45+08:00"

LOG_SQL = """WITH relevant AS (
 SELECT process_uuid FROM logs WHERE ts>=:lo AND ts<:hi
 AND process_uuid IS NOT NULL AND instr(feedback_log_body,'/fao-mvp-r-codex-') > 0 GROUP BY process_uuid
), workers AS (
 SELECT l.process_uuid,
 SUM(CASE WHEN target='codex_core::responses_retry' THEN 1 ELSE 0 END) AS retries,
 SUM(CASE WHEN target='codex_core::responses_retry'
 AND instr(feedback_log_body,'sampling_error=workspace routing discovery timed out')>0 THEN 1 ELSE 0 END) AS expired,
 SUM(CASE WHEN target='codex_core::responses_retry'
 AND instr(feedback_log_body,'sampling_error=workspace routing discovery failed')>0 THEN 1 ELSE 0 END) AS unavailable,
 MAX(CASE WHEN target='codex_models_manager::manager'
 AND instr(feedback_log_body,'failed to refresh available models: request timed out')>0 THEN 1 ELSE 0 END) AS refresh_failed
 FROM logs l JOIN relevant p USING(process_uuid) WHERE ts>=:lo AND ts<:hi GROUP BY l.process_uuid
)
SELECT COUNT(*) AS workers,COALESCE(SUM(retries),0) AS sampling_retry_records,
 COALESCE(SUM(expired),0) AS workspace_discovery_timeout_records,
 COALESCE(SUM(unavailable),0) AS workspace_discovery_failure_records,
 COUNT(*) FILTER(WHERE expired+unavailable>0) AS workers_with_discovery_issue,
 COUNT(*) FILTER(WHERE expired>0 AND unavailable>0) AS workers_with_both_types,
 COALESCE(SUM(refresh_failed),0) AS workers_with_model_list_timeout
 FROM workers"""


def worker_counts(db, start, end):
    lo, hi = [int(datetime.fromisoformat(s).timestamp()) for s in (start, end)]
    row = db.execute(LOG_SQL, dict(lo=lo, hi=hi)).fetchone()
    return dict(start=start, end_exclusive=end, **dict(row))


def logs():
    path = Path.home() / ".codex/logs_2.sqlite"
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3) as c:
        c.execute("PRAGMA query_only=ON")
        c.row_factory = sqlite3.Row
        c.execute("BEGIN")
        return dict(
            scheduled=worker_counts(c, START, END),
            isolated_pair=worker_counts(c, PROBE_START, PROBE_END),
            limits="Aggregate within time windows for the temporary project SDK workers. Not a one-to-one process-to-role mapping. Zero after log rotation is not evidence of absence.",
        )


CTE = """WITH cohort AS (
 SELECT r.run_id,r.created_at,r.run_status,r.trigger_payload->>'instrument' AS instrument,
 s.content AS snap,a.content AS scan FROM agent_checkpoint.v3_autonomy_workflow_run r
 LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT'
 LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN'
 WHERE r.created_at>=:lo AND r.created_at<:hi AND r.trigger_payload->>'account_id'=:acc
 AND r.trigger_payload->>'decision_scope'=:scope AND r.trigger_payload->>'instrument'=ANY(:instruments)
), calls AS (
 SELECT t.run_id,t.task_key,t.content FROM agent_shadow.expert_trace t JOIN cohort USING(run_id)
 WHERE t.content->>'implementation_kind'='LLM_PROVIDER' AND t.task_key<>'arch007:producer-claim'
 AND t.recorded_at<:hi
) """


def workflows():
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert (
        cfg["decision_scope"] == "main-lh-i-simulation"
        and len(set(cfg["instruments"])) == 10
        and cfg["real_routing_enabled"] is False
    )
    args = dict(
        acc=cfg["account_id"],
        scope=cfg["decision_scope"],
        instruments=cfg["instruments"],
        lo=datetime.fromisoformat(START),
        hi=datetime.fromisoformat(END),
    )
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    with db.connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        assert c.scalar(text("SHOW transaction_read_only")) == "on"
        assert c.scalar(text("SELECT transaction_timestamp()")) > args["hi"]

        def q(sql):
            return c.execute(text(CTE + sql), args)

        result = (
            q(""" SELECT COUNT(*) AS workflows, COUNT(DISTINCT run_id) AS distinct_workflows,
          COUNT(*) FILTER(WHERE snap IS NOT NULL) AS with_snapshot,
          COUNT(*) FILTER(WHERE snap->'learning_inputs'='[]'::jsonb) AS empty_learning_inputs,
          COUNT(*) FILTER(WHERE coalesce(snap->'trade_review_inputs','[]'::jsonb)='[]'::jsonb) AS no_trade_review_inputs,
              COUNT(DISTINCT snap->'trade_review_inputs') FILTER(WHERE jsonb_array_length(snap->'trade_review_inputs')>0) AS unique_nonempty_review_arrays,
              (SELECT count(DISTINCT src->>'source_episode_key') FROM cohort ch,
               LATERAL jsonb_array_elements(ch.snap->'trade_review_inputs') src) AS historical_episodes,
              (SELECT count(*) FROM cohort ch,
               LATERAL jsonb_array_elements(ch.snap->'trade_review_inputs') src
               WHERE (src->>'recorded_at')::timestamptz>=:lo OR src->>'implementation_kind' IS DISTINCT FROM 'DETERMINISTIC_OWNER_FACT_REVIEW'
                 OR src->>'activation_allowed' IS DISTINCT FROM 'false' OR src->>'qualification_changed' IS DISTINCT FROM 'false') AS new_or_unsafe_review_entries,
              (SELECT max(src->>'recorded_at') FROM cohort ch, LATERAL jsonb_array_elements(ch.snap->'trade_review_inputs') src) AS latest_review_time,
          COUNT(*) FILTER(WHERE scan->>'candidate_ready'='true') AS ready,
          COUNT(*) FILTER(WHERE run_id IN (SELECT run_id FROM calls)) AS workflows_with_calls,
          COUNT(*) FILTER(WHERE run_id IN (SELECT run_id FROM calls) AND scan->>'decision'='DEFER'
                           AND scan->>'candidate_ready'='false' AND run_status='DEFERRED') AS safely_unadvanced,
          COUNT(*) FILTER(WHERE run_id IN (SELECT run_id FROM calls) AND scan->>'decision'='NO_TRADE') AS active_no_trade,
          COUNT(*) FILTER(WHERE run_id IN (SELECT run_id FROM calls WHERE task_key='strategy')
            AND run_id IN (SELECT run_id FROM calls WHERE task_key='main_synthesize')) AS redundant_synthesis_after_failed_strategy,
          COUNT(*) FILTER(WHERE instrument='DCE.I2701' AND scan#>>'{traces,main_select,status}'='DEFERRED') AS iron_main_incomplete,
          (SELECT COUNT(*) FROM calls WHERE content->>'status'='COMPLETED') AS completed_model_calls,
          (SELECT COUNT(*) FROM calls WHERE content ? 'output') AS calls_with_output,
          (SELECT COUNT(*) FROM calls WHERE content#>'{input,learning_inputs}'='[]'::jsonb) AS calls_without_learning,
          (SELECT COUNT(*) FROM calls WHERE content#>'{input,tool_calls}' IS NOT NULL OR jsonb_array_length(content->'tool_calls')>0) AS with_tools,
          (SELECT COUNT(*) FROM fao.arch_trade_intent i WHERE i.request_key IN
            (SELECT 'arch007:' || run_id::text FROM cohort)) AS linked_trade_intents,
          (SELECT COUNT(*) FROM agent_shadow.full_plan_review v WHERE EXISTS (
            SELECT 1 FROM cohort WHERE v.content->>'producer_run_ref'='arch007:'||run_id::text||':'||v.role)) AS full_plan_reviews
        FROM cohort""")
            .mappings()
            .one()
        )
        rows = (
            q("""SELECT task_key,content->>'status' AS status, content->>'failure_code' AS failure,
             content#>>'{timeout_provenance,origin}' AS timer,content#>>'{timeout_provenance,wait_stage}' AS stage,
             content#>>'{provider_receipt,status}' AS provider_status,content#>>'{provider_receipt,provider_failure,code}' AS backend,
             count(*) AS n FROM calls GROUP BY 1,2,3,4,5,6,7 ORDER BY 1,2,3""")
            .mappings()
            .all()
        )
        issues = Counter()
        for row in rows:
            if row.timer == "LOCAL_TRANSPORT_TIMER" and row.stage == "turn_notification":
                issues["waiting_for_turn_at_deadline"] += row.n
            elif row.provider_status == "failed":
                issues["explicit_failed_replies"] += row.n
            else:
                issues["other"] += row.n
        assert result.workflows == result.distinct_workflows
        assert not result.completed_model_calls and not result.calls_with_output
    db.dispose()
    return dict(
        start=START, end_exclusive=END, counts=dict(result), roles=[dict(r) for r in rows], call_categories=issues
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ephemeral-worker-counts", action="store_true")
    cmd = parser.parse_args()
    results = {"durable": workflows()}
    if cmd.ephemeral_worker_counts:
        results["rotating_worker_logs"] = logs()
    print(json.dumps(results, indent=2, ensure_ascii=False))
