"""Read only natural Main outcomes in the currently installed reviewed generation."""

import argparse
from collections import Counter
from datetime import UTC, datetime
import json
from pathlib import Path

from sqlalchemy import create_engine, text


TERMINAL = frozenset({"COMPLETED", "DEFERRED", "FAILED"})


def deepest_stage(row):
    if not row["producer_pinned"]:
        return "AWAITING_PRODUCER_PIN" if row["run_status"] not in TERMINAL else "ENDED_BEFORE_PRODUCER_PIN"
    if row["fill_count"]:
        return "SIMULATED_FILL"
    if row["order_created"]:
        return f"SIMULATED_ORDER_{row['order_status']}"
    if row["owner_intent"]:
        return f"OWNER_{row['owner_intent_outcome']}"
    if row["run_status"] not in TERMINAL:
        return "IN_PROGRESS"
    if row["candidate_ready"]:
        return "FULL_PLAN_OR_QUALIFICATION_STOP"
    if row["snapshot_expired"] or row["data_status"] == "BLOCKED":
        return "DATA_STOP"
    if row["failure_code"] or row["run_status"] == "FAILED" or any(call["failure"] for call in row["traces"]):
        return "WORKFLOW_OR_MODEL_FAILURE"
    if row["decision"] in {"DEFER", "NO_TRADE"}:
        return row["decision"]
    return "TERMINAL_WITHOUT_DECISION"


def collect_rows(connection, params):
    rows = [
        dict(item)
        for item in connection.execute(
            text("""
SELECT r.run_id::text,r.created_at,r.updated_at,r.run_status,r.trigger_origin,
       r.trigger_payload->>'scheduled_for' AS scheduled_for,r.trigger_payload->>'instrument' AS instrument,
       r.trigger_payload->>'phase_start' AS phase_start,
       pin.run_id IS NOT NULL AS producer_pinned,
       s.content->>'source' AS snapshot_source,s.content->>'snapshot_at' AS snapshot_at,
       s.content->>'expired'='true' AS snapshot_expired,
       s.content->'research_quote_window'->>'status' AS quote_window_status,
       CASE WHEN jsonb_typeof(s.content->'research_quote_window'->'records')='array'
            THEN jsonb_array_length(s.content->'research_quote_window'->'records') END AS quote_window_samples,
       a.content->>'decision' AS decision,a.content->'strategy_data_assessment'->>'status' AS data_status,
       a.content->'graph_budget'->>'mode' AS review_budget_mode,
       a.content->'strategy_data_assessment'->>'quote_window_boundary_mode' AS quote_window_boundary_mode,
       a.content->'strategy_data_assessment'->'gaps' AS data_gaps,
       a.content->>'failure_code' AS failure_code,
       COALESCE(a.content->>'candidate_ready'='true',false) AS candidate_ready,
       a.content->'internal_runtime'->>'reason' AS full_plan_or_owner_reason,
       i.request_key IS NOT NULL AS owner_intent,i.outcome AS owner_intent_outcome,i.reason AS owner_intent_reason,
       o.order_id IS NOT NULL AS order_created,o.status AS order_status,o.direction AS order_direction,
       o.order_id::text,o.accepted_at AS order_accepted_at,o.cancel_reason AS order_cancel_reason,
       fills.n AS fill_count,fills.first_fill_at,
       COALESCE(expert.traces,'[]'::jsonb) AS traces
FROM agent_checkpoint.v3_autonomy_workflow_run r
LEFT JOIN agent_shadow.expert_trace pin ON pin.run_id=r.run_id AND pin.task_key='arch007:producer-claim'
LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT'
LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN'
LEFT JOIN fao.arch_trade_intent i ON i.request_key='arch007:'||r.run_id::text
LEFT JOIN fao.grok_simulation_order o ON o.order_id=i.order_id AND o.account_id::text=:account
    AND o.instrument=r.trigger_payload->>'instrument'
LEFT JOIN LATERAL (
    SELECT count(*) AS n,min(f.filled_at) AS first_fill_at
    FROM fao.grok_simulation_fill f WHERE f.order_id=o.order_id
) fills ON true
LEFT JOIN LATERAL (
    SELECT jsonb_agg(jsonb_build_object(
        'role',t.task_key,'at',t.recorded_at,'status',t.content->>'status',
        'decision',t.content->'output'->>'decision','failure',t.content->>'failure_code',
        'model',t.content->'provider_receipt'->>'model','effort',t.content->'provider_receipt'->>'reasoning_effort',
        'wall_seconds',t.content->'budget'->>'wall_seconds'
    ) ORDER BY t.recorded_at,t.task_key) AS traces
    FROM agent_shadow.expert_trace t WHERE t.run_id=r.run_id
        AND (t.task_key IN ('main_select','market_regime','research','strategy','portfolio','risk_analyst',
             'pre_trade_critic','main_synthesize','execution_advisor') OR t.task_key LIKE 'arch007:%' AND t.content ? 'status')
) expert ON true
WHERE r.trigger_origin IN ('SCHEDULE','MARKET') AND r.created_at >= :resume
  AND r.trigger_idempotency_key LIKE 'arch002:%'
  AND r.trigger_payload->>'account_id' IN (:account,:typed_account)
  AND r.trigger_payload->>'decision_scope'=:scope
  AND r.trigger_payload->>'instrument'=ANY(CAST(:contracts AS text[]))
  AND (pin.run_id IS NULL OR (
      pin.content->'producer_claim'->>'producer_id'='internal-main'
      AND pin.content->'producer_claim'->>'account_id'=:account
      AND pin.content->'producer_claim'->>'decision_scope'=:scope
      AND pin.content->'producer_claim'->>'config_version'=:config
      AND pin.content->'producer_claim'->>'generation'=CAST(:generation AS text)
  ))
ORDER BY r.created_at,r.run_id
"""),
            params,
        ).mappings()
    ]
    return [dict(row, deepest_stage=deepest_stage(row)) for row in rows]


def collect(manifest_path, resume_request=None):
    manifest = json.loads(manifest_path.read_text())
    current = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert current["decision_scope"] == manifest["scope"] and current["real_routing_enabled"] is False
    assert current["binding_version"] == manifest["binding_version"] + 1
    assert current["qualified_run_versions"] == [manifest["bundle"]]
    account = current["account_id"].removeprefix("simulation_account_")
    assert account == manifest["account_id"]
    params = dict(
        account=account,
        typed_account=current["account_id"],
        scope=current["decision_scope"],
        generation=manifest["generation"] + 2,
        request=resume_request or manifest["resume_request"],
        config=current["config_version"],
        contracts=current["instruments"],
    )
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
WHERE request_id=:request AND command='resume' AND status='COMPLETED'
"""),
                params,
            ).scalar_one()
            active = (
                c.execute(
                    text("""
SELECT state, generation, config_version FROM fao.arch_producer_binding
WHERE account_id::text=:account AND decision_scope=:scope AND producer_id='internal-main'
"""),
                    params,
                )
                .mappings()
                .one()
            )
            assert active["config_version"] == params["config"] and active["generation"] == params["generation"]
            control = dict(
                c.execute(
                    text("""
SELECT paused,stop_token IS NOT NULL AS fenced FROM fao.grok_operator_control WHERE singleton
""")
                )
                .mappings()
                .one()
            )
            rows = collect_rows(c, params)
    finally:
        engine.dispose()
    pinned = [row for row in rows if row["producer_pinned"]]
    counts = Counter(row["instrument"] for row in pinned if row["run_status"] in TERMINAL)
    return {
        "observed_at": datetime.now(UTC),
        "generation": params["generation"],
        "resume": params["resume"],
        "producer_state": active["state"],
        "control": control,
        "terminal_runs_by_instrument": counts,
        "stage_counts": Counter(row["deepest_stage"] for row in rows),
        "candidates": sum(row["candidate_ready"] for row in pinned),
        "owner_intents": sum(row["owner_intent"] for row in pinned),
        "simulated_orders": sum(row["order_created"] for row in pinned),
        "simulated_fills": sum(row["fill_count"] for row in pinned),
        "run_count": len(rows),
        "runs": rows[-25:],
        "read_only": True,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--resume-request", help="Start from a later completed canonical resume of the same scope")
    args = parser.parse_args()
    print(json.dumps(collect(args.manifest, resume_request=args.resume_request), indent=2, default=str))
