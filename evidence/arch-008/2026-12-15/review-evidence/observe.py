"""ARCH-008. Single repeatable, read-only observation of this simulation only.

Run from repo root using the local venv. Does not write business state, get
market data from a provider, invoke a model, or use an operator/owner port.
Default range covers one new night and day, truncated at the DB statement time.
"""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from datetime import datetime
import json
from math import ceil
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from attribution import attribution
from schedule_check import schedule_check

TZ = ZoneInfo("Asia/Shanghai")
SCOPE = "main-lh-i-simulation"
PAIR = ("DCE.LH2701", "DCE.I2701")
FIRST = "2026-12-15T20:55:00+08:00"
LAST = "2026-12-16T15:10:00+08:00"
PREVIOUS = "2026-12-14T16:00:39+08:00"
PREVIOUS_END = "2026-12-15T15:00:00+08:00"
CONTRACTS = (
    "CZCE.CF701",
    "DCE.C2701",
    "DCE.M2701",
    "DCE.PP2701",
    "DCE.Y2705",
    "SHFE.AU2702",
    "SHFE.CU2701",
    "SHFE.FU2701",
)
FULL = "arch007:strategy_plan"


def distribution(values):
    s = sorted(x for x in values if x is not None)
    return {"n": len(s), **({f"p{p}": s[ceil(len(s) * p / 100) - 1] for p in (50, 90, 95, 100)} if s else {})}


def query(c, sql, params):
    return c.execute(text(sql), params).mappings()


def rows(c, p):
    # Do not extract prompts, raw books, economics, prose, or transport logs.
    base = """ FROM agent_checkpoint.v3_autonomy_workflow_run r
    JOIN agent_shadow.expert_trace t USING(run_id)
    WHERE r.created_at>=:start AND r.created_at<:end
    AND r.trigger_payload->>'decision_scope'=:scope
    AND t.recorded_at<:end AND t.task_key<>'arch007:producer-claim'"""
    roles = defaultdict(dict)
    for t in query(
        c,
        """SELECT r.run_id, t.task_key, t.content->>'status' AS status,
        t.content->>'failure_code' AS failure, t.content#>>'{validation_failure,code}' AS validation,
        t.content#>>'{output,decision}' AS decision,
        CASE WHEN t.task_key LIKE 'arch007:%' THEN t.content#>>'{output,verdict}'
             ELSE t.content#>>'{output,critic_verdict}' END AS verdict,
        t.content#>>'{output,severity}' AS severity,
        t.content#>>'{timeout_provenance,wait_stage}' AS timeout_stage,
        t.content#>>'{timeout_classification}' AS timeout_classification,
        (t.content#>>'{budget,wall_seconds}')::int AS assigned_seconds,
        t.content#>>'{provider_receipt,model}' AS model,
        t.content#>>'{provider_receipt,reasoning_effort}' AS effort,
        (t.content#>>'{provider_receipt,usage,totalTokens}')::int AS total_tokens,
        t.content#>>'{provider_receipt,status}' AS provider,(t.content#>>'{provider_receipt,latencyMs}')::int AS ms,
        t.content#>>'{input,snapshot,review_facts,owner_facts_status}' AS owner_projection,
        t.content#>>'{input,snapshot,window_evidence,window_status}' AS window_projection,
        t.content#>>'{input,strategy_intent_contract,version}' AS intent_contract,
        t.content#>>'{input,full_plan_contract,version}' AS full_contract,
        t.content->>'implementation_kind' AS implementation, t.content_sha256 AS sha256,
        t.recorded_at"""
        + base
        + " ORDER BY t.recorded_at,t.task_key",
        p,
    ):
        assert t.task_key not in roles[t.run_id]
        roles[t.run_id][t.task_key] = {k: v for k, v in t.items() if v is not None and k not in ("run_id", "task_key")}
    result = []
    for item in query(
        c,
        """
        SELECT r.run_id, r.trigger_payload->>'instrument' AS instrument,
        r.trigger_origin, r.created_at, r.trigger_payload->>'scheduled_for' AS scheduled_for,
        CASE WHEN r.updated_at<:end THEN r.run_status ELSE 'UPDATED_AFTER_CUTOFF' END AS run_status,
        CASE WHEN r.updated_at<:end THEN r.current_stage END AS current_stage,
        CASE WHEN r.updated_at<:end THEN r.updated_at END AS updated_at,
        s.content->>'snapshot_at' AS snapshot_at,
        coalesce(r.trigger_payload->>'trading_date',s.content->>'trading_date') AS trading_date,
        coalesce(r.trigger_payload->>'session',s.content->>'session') AS session, s.content->>'source' AS source,
        s.content->>'owner_facts_status' AS owner_status, s.content->>'research_bar_status' AS bars,
        s.content#>>'{research_bar_series,300,research_bar_status}' AS bars_300,
        jsonb_array_length(s.content::jsonb#>'{research_quote_window,records}') AS quote_samples,
        a.recorded_at AS scan_at,a.content->>'decision' AS decision, a.content->>'failure_code' AS failure,
        a.content#>>'{strategy_data_assessment,status}' AS eligibility,
        a.content#>>'{selection_dispatch,reason}' AS dispatch,
        a.content#>>'{deterministic_entry,input_failure}' AS entry_failure,
        a.content#>'{deterministic_entry,evaluations,0,blockers}' AS long_blockers,
        a.content#>'{deterministic_entry,evaluations,1,blockers}' AS short_blockers,
        a.content#>>'{deterministic_entry,candidate,direction}' AS triggered,
        (a.content->>'candidate_ready')::boolean AS ready,
        a.content#>>'{internal_runtime,outcome}' AS runtime_outcome,
        CASE WHEN a.content#>>'{internal_runtime,reason}' ~ '^[A-Z][A-Z_0-9]{1,78}$'
             THEN a.content#>>'{internal_runtime,reason}'
             WHEN a.content#>>'{internal_runtime,reason}' IS NOT NULL THEN 'NON_CODE_REASON' END AS runtime_reason,
        a.content#>>'{producer_claim,generation}' AS generation,
        (a.content#>>'{graph_budget,specialist_wall_seconds}')::integer AS specialist_budget_seconds,
        (a.content#>>'{graph_budget,max_wall_seconds}')::integer AS graph_budget_seconds,
        a.content_sha256 AS scan_digest
        FROM agent_checkpoint.v3_autonomy_workflow_run r
        LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT' AND s.recorded_at<:end
        LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN' AND a.recorded_at<:end
        WHERE r.created_at>=:start AND r.created_at<:end
        AND r.trigger_payload->>'decision_scope'=:scope
        ORDER BY r.created_at,r.run_id
        """,
        p,
    ):
        row = {k: v for k, v in item.items() if v is not None}
        assert item.instrument in PAIR + CONTRACTS
        row["roles"] = roles[item.run_id]
        if item.scan_at and item.snapshot_at:
            row["snapshot_to_scan_ms"] = round(
                (item.scan_at - datetime.fromisoformat(item.snapshot_at)).total_seconds() * 1000
            )
        result.append(row)
    assert len(result) == len({r["run_id"] for r in result})
    return result


def count_by(items):
    return dict(sorted(Counter(items).items()))


def strategy_label(row):
    t = row["roles"].get("strategy")
    if t:
        if t.get("status") == "COMPLETED":
            return t.get("decision", "OTHER_COMPLETED")
        if e := t.get("validation"):
            return "INVALID/" + e
        if t.get("provider") == "failed":
            return "PROVIDER_FAILED"
        return t.get("failure") or t.get("status") or "UNKNOWN"
    if not row.get("scan_at"):
        return "NO_SCAN_AS_OF_CUTOFF"
    if row.get("failure"):
        return "NOT_CALLED/" + row["failure"]
    if row.get("entry_failure"):
        return "NOT_CALLED/" + row["entry_failure"]
    if row.get("long_blockers") is not None:
        return "NOT_CALLED/DETERMINISTIC_FILTER"
    if row.get("eligibility") == "BLOCKED" or row.get("quote_samples") == 1:
        return "NOT_CALLED/DATA_GAP"
    return "NOT_CALLED/OTHER"


def aggregate(items):
    roles = defaultdict(list)
    for r in items:
        for k, t in r["roles"].items():
            roles[k].append(t)
    return dict(
        runs=len(items),
        scans=sum("scan_at" in r for r in items),
        origins=count_by(r["trigger_origin"] for r in items),
        strategy=count_by(strategy_label(r) for r in items),
        completed_proposals=sum(strategy_label(r) == "CANDIDATE" for r in items),
        ready=sum(bool(r.get("ready")) for r in items),
        full_phase_entries=sum(FULL in r["roles"] for r in items),
        ready_runtime_outcome=count_by(r.get("runtime_outcome", "UNKNOWN") for r in items if r.get("ready")),
        ready_runtime_reason=count_by(r.get("runtime_reason", "UNKNOWN") for r in items if r.get("ready")),
        eligibility=count_by(r["eligibility"] for r in items if "eligibility" in r),
        scan_failures=count_by(r["failure"] for r in items if "failure" in r),
        scheduled_and_source_workflow_states=count_by(r.get("run_status", "UNKNOWN") for r in items),
        decision=count_by(r.get("decision", "NO_SCAN") for r in items),
        triggered=count_by(r["triggered"] for r in items if "triggered" in r),
        deterministic_failures=count_by(
            err for r in items for k in ("long_blockers", "short_blockers") for err in r.get(k, [])
        ),
        bar_status=count_by(r.get("bars", "NO_STATUS") for r in items),
        status_300=count_by(r["bars_300"] for r in items if "bars_300" in r),
        by_role={
            name: dict(
                status=count_by(t.get("status", "MISSING") for t in ts),
                decision=count_by(t["decision"] for t in ts if "decision" in t and t.get("status") == "COMPLETED"),
                verdict=count_by(t["verdict"] for t in ts if "verdict" in t and t.get("status") == "COMPLETED"),
                severity=count_by(t["severity"] for t in ts if "severity" in t and t.get("status") == "COMPLETED"),
                validation=count_by(t["validation"] for t in ts if "validation" in t),
                full_contract=count_by(t["full_contract"] for t in ts if "full_contract" in t),
                owner_views=count_by(t["owner_projection"] for t in ts if "owner_projection" in t),
                window_views=count_by(t["window_projection"] for t in ts if "window_projection" in t),
                failure=count_by(t["failure"] for t in ts if "failure" in t),
                timeout_stage=count_by(t["timeout_stage"] for t in ts if "timeout_stage" in t),
                provider_status=count_by(t["provider"] for t in ts if "provider" in t),
                budget_seconds=distribution(t.get("assigned_seconds") for t in ts),
                total_tokens=distribution(t.get("total_tokens") for t in ts),
                models=count_by(t["model"] + "/" + t.get("effort", "UNKNOWN") for t in ts if "model" in t),
                completed_ms=distribution(t.get("ms") for t in ts if t.get("status") == "COMPLETED"),
            )
            for name, ts in sorted(roles.items())
        },
        strategy_formats=count_by(t["intent_contract"] for t in roles.get("strategy", []) if "intent_contract" in t),
        owner_views=count_by(t["owner_projection"] for t in roles.get("strategy", []) if "owner_projection" in t),
        window_views=count_by(t["window_projection"] for t in roles.get("strategy", []) if "window_projection" in t),
        snapshot_to_scan_ms=distribution(r.get("snapshot_to_scan_ms") for r in items),
    )


def inspect(c, start, until):
    assert start.tzinfo and until.tzinfo and start < until
    assert c.scalar(text("SHOW transaction_read_only")) == "on"
    now = c.scalar(text("SELECT transaction_timestamp()"))
    end = min(now, until)
    p = dict(start=start, end=end, scope=SCOPE)
    records = rows(c, p)
    total = aggregate(records)
    result = dict(
        protocol="ARCH-008-owned-simulation-observation/1",
        range_start=start,
        planned_end_exclusive=until,
        observed_before=end,
        read_at=now,
        not_yet_started=now < start,
        all=total,
        direct=aggregate([r for r in records if r["instrument"] in CONTRACTS]),
        by_symbol={s: aggregate([r for r in records if r["instrument"] == s]) for s in PAIR + CONTRACTS},
        publications=list(
            map(
                dict,
                query(
                    c,
                    """select instrument,metadata->>'duration_seconds' as duration,
        count(*) as publications,min(published_at) as first_publication,max(acquired_at) as last_acquired,
        max(published_at) as last_publication
        from fao.research_bar_publication where published_at>=:start and published_at<:end
        and instrument in ('DCE.LH2701','DCE.I2701') group by 1,2 order by 1,2""",
                    p,
                ),
            )
        ),
        unscoped_table_counts={},
        attribution=attribution(c, p) if end > start else None,
        calendar=schedule_check(records, start, end) if end > start else None,
        current={},
        records=records,
    )
    for key, table, column in [
        ("full_reviews", "agent_shadow.full_plan_review", "recorded_at"),
        ("intents", "fao.arch_trade_intent", "recorded_at"),
        ("orders", "fao.grok_simulation_order", "accepted_at"),
        ("fills", "fao.grok_simulation_fill", "filled_at"),
        ("ledger_entries", "fao.grok_simulation_ledger", "recorded_at"),
        ("reviews", "fao.arch_learning_episode", "reviewed_at"),
        ("learning_results", "fao.arch_learning_result", "recorded_at"),
    ]:
        result["unscoped_table_counts"][key] = c.execute(
            text(f"SELECT count(*) FROM {table} WHERE {column}>=:start AND {column}<:end"), p
        ).scalar_one()
    for label, q in {
        "control": "SELECT paused, stop_token is not null AS stopped,updated_at FROM fao.grok_operator_control WHERE singleton",
        "service": "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton",
        "producer": "SELECT generation,state,producer_id,config_version FROM fao.arch_producer_binding WHERE decision_scope=:scope",
        "exposure": """SELECT (SELECT count(*) FROM fao.grok_simulation_lot WHERE quantity>0) AS open_lots,
            (SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')) AS pending""",
    }.items():
        result["current"][label] = dict(query(c, q, p).one())
    if result["attribution"]:
        attributed = result["attribution"]["counts"]
        assert attributed["workflow_runs"] == total["runs"]
        assert attributed["expert_traces"] == sum(len(r["roles"]) for r in records)
    return result


def read(start, until):
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    try:
        with db.connect() as c, c.begin():
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
            return inspect(c, start, until)
    finally:
        db.dispose()


def short(result):
    print("read at", result["read_at"], "before", result["observed_before"], "started", not result["not_yet_started"])
    print("runs/scans/ready", *(result["all"][k] for k in ("runs", "scans", "ready")))
    if result["attribution"]:
        print(
            "business",
            {k: v for k, v in result["attribution"]["counts"].items() if v or k in ("direct_orders", "direct_fills")},
        )
        schedule = result["calendar"]["SCHEDULE"]
        print(
            "calendar",
            {
                k: schedule[k]
                for k in (
                    "nominal_slots",
                    "observed_slots",
                    "missing_enqueues",
                    "unexpected_records",
                    "duplicate_enqueues",
                    "open_slot_unobserved",
                    "warmup_not_due",
                )
            },
        )
    for key in ["direct", *PAIR]:
        g = result[key] if key == "direct" else result["by_symbol"][key]
        print(key, g["runs"], g["strategy"], g["owner_views"] if key == "direct" else g["bar_status"])
    print(
        "publications",
        [
            (b["instrument"], b["duration"], b["publications"], str(b["last_publication"]))
            for b in result["publications"]
        ],
    )
    print(
        "service",
        result["current"]["service"]["status"],
        "last_quote",
        result["current"]["service"]["last_quote_at"],
        "exposure",
        result["current"]["exposure"],
        "control",
        result["current"]["control"]["paused"],
        result["current"]["control"]["stopped"],
        "producer",
        result["current"]["producer"]["state"],
        result["current"]["producer"]["generation"],
    )


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--start", type=datetime.fromisoformat, default=FIRST)
    parser.add_argument("--end", type=datetime.fromisoformat, default=LAST)
    parser.add_argument("--short", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    output = read(args.start, args.end)
    if args.out:
        with args.out.open("x") as f:
            json.dump(output, f, indent=2, default=str, ensure_ascii=False)
            f.write("\n")
    if args.short:
        short(output)
    elif not args.out:
        print(json.dumps(output, indent=2, default=str, ensure_ascii=False))
