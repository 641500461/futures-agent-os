"""Reproduce the fixed, read-only post-release Main audit to 14:37 CST."""

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import runpy
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


RESUME = datetime.fromisoformat("2026-12-01T20:36:02.424003+08:00")
END = datetime.fromisoformat("2026-12-02T14:37:00+08:00")
CLOSING_END = datetime.fromisoformat("2026-12-02T07:01:07.552204+00:00")
SHANGHAI = ZoneInfo("Asia/Shanghai")
EXAMPLE_SLOTS = {"2026-12-02 09:30", "2026-12-02 14:20"}
QUERY = """
SELECT r.run_id::text, t.task_key, t.recorded_at AS checkpoint_recorded_at,
       t.content->>'started_at' AS started_at, t.content->>'finished_at' AS finished_at,
       t.content->>'failure_code' AS failure_code, t.content->'timeout_provenance'->>'wait_stage' AS wait_stage,
       t.content->'output'->>'decision' AS role_decision,
       t.content->'provider_receipt'->'provider_failure'->>'code' AS provider_failure_code,
       (t.content->'budget'->>'wall_seconds')::int AS allotted_seconds,
       a.content->>'started_at' AS graph_started_at, a.content->>'finished_at' AS graph_finished_at
FROM agent_checkpoint.v3_autonomy_workflow_run r
JOIN agent_shadow.expert_trace t USING (run_id)
JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN'
WHERE r.run_id::text=ANY(CAST(:runs AS text[]))
  AND t.task_key IN ('main_select','strategy','pre_trade_critic','portfolio','risk_analyst','main_synthesize')
ORDER BY r.created_at, t.recorded_at
"""


def seconds(later, earlier):
    if later and earlier:
        values = [datetime.fromisoformat(value) if isinstance(value, str) else value for value in (later, earlier)]
        return round((values[0] - values[1]).total_seconds(), 3)
    return None


def local(raw):
    return datetime.fromisoformat(raw).astimezone(SHANGHAI) if raw else None


def instrument_breakdown(rows):
    if any(row["run_status"] not in ("COMPLETED", "DEFERRED", "FAILED") for row in rows):
        raise ValueError("Expected terminal closing cohort")
    result = {}
    for contract in sorted({row["instrument"] for row in rows}):
        selected = [row for row in rows if row["instrument"] == contract]
        strategy = [trace for row in selected for trace in row["traces"] if trace["role"] == "strategy"]
        result[contract] = dict(
            runs=len(selected),
            stages=Counter(row["deepest_stage"] for row in selected),
            data_sufficient=sum(row["data_status"] == "DATA_SUFFICIENT" for row in selected),
            strategy_completed=sum(trace["status"] == "COMPLETED" for trace in strategy),
            strategy_decisions=Counter(trace["decision"] for trace in strategy if trace["decision"] is not None),
            candidates=sum(row["candidate_ready"] for row in selected),
            owner_intents=sum(row["owner_intent"] for row in selected),
            simulated_orders=sum(row["order_created"] for row in selected),
            simulated_fills=sum(row["fill_count"] for row in selected),
        )
    return result


def main(closing_breakdown=False):
    older = Path("evidence/arch-008/2026-12-01/candidate-proposal-fix/natural_readback.py")
    readback = runpy.run_path(str(older))
    config = json.loads(Path(".runtime/maint004/installed.json").read_text())
    manifest = json.loads(Path(".runtime/main-review-budget-20261201/release/manifest.ready.json").read_text())
    assert config["decision_scope"] == "main-lh-i-simulation" and config["real_routing_enabled"] is False
    assert manifest["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    params = dict(
        account=manifest["account_id"],
        typed_account=config["account_id"],
        scope=config["decision_scope"],
        generation=25,
        config=config["config_version"],
        contracts=config["instruments"],
        resume=RESUME,
    )
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=15000"},
    )
    cutoff = CLOSING_END if closing_breakdown else END
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
        connection.execute(text("SET TRANSACTION READ ONLY"))
        rows = [
            row
            for row in readback["collect_rows"](connection, params)
            if row["created_at"] < cutoff and row["updated_at"] < cutoff
        ]
        traces = (
            []
            if closing_breakdown
            else [
                dict(r)
                for r in connection.execute(
                    text(QUERY),
                    {"runs": [r["run_id"] for r in rows]},
                ).mappings()
            ]
        )
    engine.dispose()
    if closing_breakdown:
        output = dict(resume=RESUME, cutoff=CLOSING_END, read_only=True, breakdown=instrument_breakdown(rows))
        print(json.dumps(output, default=str, indent=2))
        return

    role_failures = Counter((t["task_key"], t["failure_code"], t["wait_stage"]) for t in traces if t["failure_code"])
    provider_failures = Counter(t["provider_failure_code"] for t in traces if t["provider_failure_code"])
    role_decisions = Counter((t["task_key"], t["role_decision"]) for t in traces if t["role_decision"])
    by_run = {row["run_id"]: row for row in rows}
    field_examples = []
    prior_by_run = {}
    for trace in traces:
        row = by_run[trace["run_id"]]
        due = local(row["scheduled_for"])
        if due is None or due.strftime("%Y-%m-%d %H:%M") not in EXAMPLE_SLOTS:
            continue
        prior_end = prior_by_run.get(trace["run_id"], trace["graph_started_at"])
        field_examples.append(
            {
                "instrument": row["instrument"],
                "local_slot": due.isoformat(),
                "role": trace["task_key"],
                "elapsed_since_prior_role_or_graph_start_s": seconds(trace["started_at"], prior_end),
                "role_elapsed_s": seconds(trace["finished_at"], trace["started_at"]),
                "trace_checkpoint_insert_lag_s": seconds(trace["checkpoint_recorded_at"], trace["finished_at"]),
                "graph_elapsed_s": seconds(trace["graph_finished_at"], trace["graph_started_at"]),
                "allotted_s": trace["allotted_seconds"],
                "failure": trace["failure_code"],
                "wait_stage": trace["wait_stage"],
            }
        )
        prior_by_run[trace["run_id"]] = trace["finished_at"]

    opening = []
    for row in rows:
        due = local(row["scheduled_for"])
        if due is not None and due == local(row["phase_start"]):
            opening.append(
                dict(
                    instrument=row["instrument"],
                    scheduled_for=due.isoformat(),
                    enqueue_delay_seconds=seconds(row["created_at"], due),
                    samples=row["quote_window_samples"],
                    data=row["data_status"],
                    stage=row["deepest_stage"],
                )
            )
    output = {
        "canonical_resume": RESUME,
        "cutoff_exclusive": END,
        "read_only": True,
        "total_runs": len(rows),
        "stages": dict(Counter(row["deepest_stage"] for row in rows)),
        "data_sufficient": sum(row["data_status"] == "DATA_SUFFICIENT" for row in rows),
        "candidate_ready": sum(row["candidate_ready"] for row in rows),
        "canonical_owner_intents": sum(row["owner_intent"] for row in rows),
        "simulated_orders": sum(row["order_created"] for row in rows),
        "simulated_fills": sum(row["fill_count"] for row in rows),
        "failure_codes": dict(Counter(row["failure_code"] for row in rows if row["failure_code"])),
        "role_failures": [
            dict(role=role, code=code, wait_stage=stage, count=count)
            for (role, code, stage), count in role_failures.items()
        ],
        "provider_returned_failure_codes": dict(provider_failures),
        "role_decisions": [
            dict(role=role, decision=decision, count=count) for (role, decision), count in role_decisions.items()
        ],
        "opening_slots": opening,
        "timing_examples": field_examples,
    }
    print(json.dumps(output, default=str, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--closing-breakdown", action="store_true", help="Summarize the fixed 15:01 closing cohort")
    main(closing_breakdown=parser.parse_args().closing_breakdown)
