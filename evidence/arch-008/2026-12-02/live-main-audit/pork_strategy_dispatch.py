"""Recompute the Dec 2 pork selector-to-strategy split in a read-only snapshot."""

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


MANIFEST = Path(".runtime/main-live-audit-20261202/release-source/manifest.ready.json")
QUERY = text("""
SELECT w.trigger_payload->>'scheduled_for' AS slot, a.content->>'started_at' AS graph_started,
       a.content->>'finished_at' AS graph_finished, a.content->>'failure_code' AS graph_failure,
       snap.content->>'snapshot_at' AS snapshot_at, snap.content->>'phase_end' AS phase_end,
       a.content->'graph_budget'->>'effective_wall_seconds' AS effective_graph_wall,
       a.content->'graph_budget'->>'provider_dispatch_seconds' AS provider_dispatch,
       a.content->'graph_budget'->>'max_wall_seconds' AS nominal_graph_wall,
       a.content->'graph_budget'->>'synthesis_reserve_seconds' AS synthesis_reserve,
       a.content->'strategy_data_assessment'->>'status' AS data_assessment,
       a.content->'fan_in'->'executions' AS fan_in,
       m.content->'output'->'roles' AS selected_roles, m.content->>'started_at' AS select_started,
       m.content->>'finished_at' AS select_finished, s.content->>'started_at' AS strategy_started,
       s.content->>'finished_at' AS strategy_finished, s.content->'budget'->>'wall_seconds' AS allotted,
       s.content->>'status' AS strategy_status, s.content->'output'->>'decision' AS strategy_decision,
       s.content->'timeout_provenance'->>'wait_stage' AS wait_stage, s.content->>'failure_code' AS failure
FROM agent_checkpoint.v3_autonomy_workflow_run w
JOIN agent_shadow.expert_trace pin ON pin.run_id=w.run_id AND pin.task_key='arch007:producer-claim'
JOIN agent_shadow.artifact a ON a.run_id=w.run_id AND a.kind='OPPORTUNITY_SCAN'
JOIN agent_shadow.artifact snap ON snap.run_id=w.run_id AND snap.kind='SNAPSHOT'
LEFT JOIN agent_shadow.expert_trace m ON m.run_id=w.run_id AND m.task_key='main_select'
LEFT JOIN agent_shadow.expert_trace s ON s.run_id=w.run_id AND s.task_key='strategy'
WHERE w.trigger_payload->>'instrument'='DCE.LH2701'
 AND w.trigger_payload->>'decision_scope'=:scope AND w.trigger_origin IN ('SCHEDULE','MARKET')
 AND pin.content->'producer_claim'->>'producer_id'='internal-main'
 AND pin.content->'producer_claim'->>'account_id'=:account
 AND pin.content->'producer_claim'->>'generation'='25'
 AND w.created_at >= '2026-12-02 09:00:00+08:00' AND w.updated_at < '2026-12-02 15:01:07.552204+08:00'
 AND w.run_status IN ('COMPLETED','DEFERRED','FAILED')
ORDER BY w.created_at,w.run_id
""")


def elapsed(end, start):
    if end and start:
        return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 3)
    return None


def collect():
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    assert manifest["scope"] == "main-lh-i-simulation" and manifest["generation"] == 25
    args = dict(scope=manifest["scope"], account=manifest["account_id"])
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=15000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            rows = list(connection.execute(QUERY, args).mappings())
    finally:
        engine.dispose()

    selected = []
    for row in rows:
        if "strategy" not in (row["selected_roles"] or []):
            continue
        strategy = next(item for item in row["fan_in"] if item["task"]["task_key"] == "strategy")
        selected.append(
            dict(
                slot=datetime.fromisoformat(row["slot"]).astimezone(ZoneInfo("Asia/Shanghai")).isoformat(),
                data=row["data_assessment"],
                graph_failure=row["graph_failure"],
                graph_seconds=elapsed(row["graph_finished"], row["graph_started"]),
                graph_to_selector_seconds=elapsed(row["select_started"], row["graph_started"]),
                selector_seconds=elapsed(row["select_finished"], row["select_started"]),
                selector_to_strategy_seconds=elapsed(row["strategy_started"], row["select_finished"]),
                strategy_seconds=elapsed(row["strategy_finished"], row["strategy_started"]),
                strategy_finished_from_graph_start=elapsed(row["strategy_finished"], row["graph_started"]),
                graph_start_from_snapshot=elapsed(row["graph_started"], row["snapshot_at"]),
                phase_end_from_graph_start=elapsed(row["phase_end"], row["graph_started"]),
                effective_graph_wall_seconds=float(row["effective_graph_wall"]),
                nominal_graph_wall_seconds=int(row["nominal_graph_wall"]),
                graph_provider_dispatch_seconds=int(row["provider_dispatch"]),
                synthesis_reserve_seconds=int(row["synthesis_reserve"]),
                strategy_budget_seconds=int(row["allotted"]) if row["allotted"] is not None else None,
                strategy_status=row["strategy_status"],
                strategy_decision=row["strategy_decision"],
                local_timeout_stage=row["wait_stage"],
                strategy_failure=row["failure"],
                parallel_status=strategy["status"],
                parallel_reason=strategy["reason"],
            )
        )
    completed = [row for row in selected if row["strategy_status"] == "COMPLETED"]
    failed = [row for row in selected if row["strategy_failure"] is not None]
    no_receipt = [row for row in selected if row["strategy_status"] is None]
    assert len(selected) == len(completed) + len(failed) + len(no_receipt)
    successful_seconds = [row["strategy_seconds"] for row in completed]
    return dict(
        read_only=True,
        production_changes=0,
        runs=len(rows),
        selected_strategy=len(selected),
        selected_data_sufficient=sum(item["data"] == "DATA_SUFFICIENT" for item in selected),
        completed_decisions=dict(Counter(row["strategy_decision"] for row in completed)),
        failed_local_timers=dict(Counter(row["local_timeout_stage"] for row in failed)),
        local_timer_budgets_seconds=sorted(row["strategy_budget_seconds"] for row in failed),
        no_strategy_receipt_status=dict(Counter(row["parallel_status"] for row in no_receipt)),
        completed_strategy_min_seconds=min(successful_seconds),
        completed_strategy_median_seconds=round(median(successful_seconds), 3),
        rows=selected,
    )


if __name__ == "__main__":
    print(json.dumps(collect(), indent=2, ensure_ascii=False))
