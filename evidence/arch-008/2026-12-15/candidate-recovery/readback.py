"""Read-only diagnosis of the local simulation before the December 15 repair."""

from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_experts import _validate_output
from futures_agent_os.agent_orchestration.research_proposals import InstalledResearchProjection

BEGIN = "2026-11-15T00:00:00+08:00"
END = "2026-12-15T15:00:00+08:00"
RESTORED = datetime.fromisoformat("2026-12-14T16:00:39+08:00")
PARAMS = {"start": BEGIN, "end": END, "scope": "main-lh-i-simulation"}


def inspect(connection):
    records = connection.execute(
        text("""
        SELECT r.run_id, r.created_at, r.trigger_payload, a.recorded_at,
               a.content->>'candidate_ready' AS ready, a.content->>'failure_code' AS failure,
               a.content#>>'{traces,main_select,status}' AS main_status,
               a.content#>'{traces,main_select,output,roles}' AS main_roles,
               t.content->>'status' AS status, t.content->>'failure_code' AS strategy_error,
               t.content#>>'{provider_receipt,status}' AS receipt_status,
               t.content#>>'{output,decision}' AS decision,
               t.content#>'{output,deterministic_entry,candidate}' AS signal,
               p.content#>>'{output,critic_verdict}' AS verdict
        FROM agent_checkpoint.v3_autonomy_workflow_run r
        JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN'
        LEFT JOIN agent_shadow.expert_trace t ON t.run_id=r.run_id AND t.task_key='strategy'
        LEFT JOIN agent_shadow.expert_trace p ON p.run_id=r.run_id AND p.task_key='pre_trade_critic'
        WHERE a.recorded_at>=:start AND a.recorded_at<:end
        AND r.trigger_payload->>'decision_scope'=:scope ORDER BY r.created_at
        """),
        PARAMS,
    ).all()
    stages = Counter()
    pair = Counter()
    signals = []
    others = Counter()
    replay = Counter()
    early = Counter()
    recent = Counter()
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    for row in records:
        sym = row.trigger_payload["instrument"]
        stages["terminal_scans"] += 1
        stages["strategy_traces"] += int(row.status is not None)
        stages["strategy_completed"] += int(row.status == "COMPLETED")
        stages["strategy_proposals"] += int(row.decision == "CANDIDATE")
        stages["critic_verdicts"] += int(row.verdict is not None)
        stages["ready_for_full_plan"] += int(row.ready == "true")
        if row.decision == "CANDIDATE":
            signals.append(
                {
                    "run": str(row.run_id),
                    "instrument": sym,
                    "at": row.created_at.isoformat(),
                    "direction": row.signal["direction"],
                    "verdict": row.verdict,
                    "target_net_scenario_cny": row.signal["estimated_stressed_target_net_cny"],
                    "stop_loss_scenario_cny": row.signal["estimated_stressed_stop_loss_cny"],
                }
            )
        if row.created_at < datetime.fromisoformat("2026-12-08T12:05:00+08:00"):
            if row.status:
                early[row.decision if row.status == "COMPLETED" else "strategy_error"] += 1
            elif row.main_status == "COMPLETED":
                early["selected_without_trace" if "strategy" in (row.main_roles or []) else "not_selected"] += 1
            else:
                early["main_error" if row.main_status else "no_main_trace"] += 1
        if row.created_at < RESTORED:
            continue
        recent[str(row.recorded_at.date())] += 1
        if sym not in ("DCE.LH2701", "DCE.I2701"):
            key = row.decision if row.status == "COMPLETED" else row.strategy_error or "no_strategy_call"
            if key == "ValueError":
                key += f" / provider {row.receipt_status}"
            others[key] += 1
            continue
        pair[f"{sym} {row.failure}"] += 1
        event = SimpleNamespace(
            instrument=sym,
            decision_scope=PARAMS["scope"],
            phase_start=datetime.fromisoformat(row.trigger_payload["phase_start"]),
            phase_end=datetime.fromisoformat(row.trigger_payload["phase_end"]),
        )
        projection = InstalledResearchProjection(
            account_id=cfg["account_id"],
            strategy_ref=cfg["strategy_ref"],
            bar_config=cfg["research_bars"],
            proposals_enabled=cfg["research_proposals_enabled"],
            instrument=sym,
            decision_scope=PARAMS["scope"],
        )
        # Use the original enqueue time. Late acquisitions cannot repair an earlier decision.
        try:
            outcome = projection(connection, event, row.created_at)["research_bar_status"]
        except ValueError as error:
            if str(error) != "BAR_SOURCE_GRANT_NOT_EFFECTIVE":
                raise
            outcome = str(error)
        replay[f"{sym} {outcome}"] += 1

    for name, table, column in (
        ("full_plan_reviews", "agent_shadow.full_plan_review", "recorded_at"),
        ("intents", "fao.arch_trade_intent", "recorded_at"),
        ("orders", "fao.grok_simulation_order", "accepted_at"),
        ("fills", "fao.grok_simulation_fill", "filled_at"),
    ):
        stages[name] = connection.execute(
            text(f"SELECT count(*) FROM {table} WHERE {column}>=:start AND {column}<:end"), PARAMS
        ).scalar_one()
    raw = Counter()
    invalid_dates = Counter()
    for response, allowed, recorded in connection.execute(
        text("""
        SELECT t.content#>>'{provider_receipt,final_texts,0}', t.content#>'{input,allowed_refs}', t.recorded_at
        FROM agent_shadow.expert_trace t
        JOIN agent_checkpoint.v3_autonomy_workflow_run r ON r.run_id=t.run_id
        WHERE t.task_key='strategy' AND r.trigger_payload->>'decision_scope'=:scope
        AND t.recorded_at>=:start AND t.recorded_at<:end AND t.content->>'status'='DEFERRED'
        AND t.content#>>'{provider_receipt,status}'='completed'
        """),
        PARAMS,
    ):
        try:
            item = json.loads(response)
        except TypeError, ValueError:
            raw["unparseable"] += 1
            continue
        reason = "other provider or contract check"
        try:
            _validate_output(item, set(allowed), "strategy")
        except ValueError as error:
            reason = str(error)
            if item.get("decision") == "CANDIDATE" and reason == "protection max loss must be a finite positive amount":
                invalid_dates[str(recorded.date())] += 1
        raw[f"{item.get('decision')} / {reason}"] += 1
    return dict(
        start=BEGIN,
        end_exclusive=END,
        month=stages,
        proposals=signals,
        before_dual_entry=early,
        recent_scans=recent,
        pair_after_restoration=pair,
        eight_after_restoration=others,
        original_enqueue_time_bar_projection=replay,
        unaccepted_completed_provider_responses=raw,
        malformed_candidate_loss_by_date=invalid_dates,
    )


if __name__ == "__main__":
    engine = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    with engine.connect() as connection, connection.begin():
        connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        connection.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
        print(json.dumps(inspect(connection), indent=2, ensure_ascii=False))
