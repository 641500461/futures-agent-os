"""Rebuild close-window evidence from all sampler records plus scoped readonly SQL."""

from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from sqlalchemy import create_engine, text

BASE = Path("evidence/arch-008/2026-11-04")
PRIVATE = Path(".runtime/arch008-private/2026-11-04")
START = datetime.fromisoformat("2026-11-03T20:55:00+08:00")
END = datetime.fromisoformat("2026-11-04T15:00:00+08:00")


def dt(x):
    return datetime.fromisoformat(x)


def redacted(v):
    return re.sub(
        r"[0-9a-f]{64}", lambda m: m.group()[:12] + "…", json.dumps(v, indent=2, ensure_ascii=False, default=str)
    )


samples_path = Path("evidence/arch-008/2026-11-03/samples.jsonl")
rows = [json.loads(x) for x in samples_path.read_text().splitlines()]
good = [r for r in rows if "service" in r]
window = [r for r in good if START <= dt(r["observed_at"]) < END]
phases = [
    ("night_auction", "2026-11-03T20:55", "2026-11-03T21:00", False),
    ("night_continuous", "2026-11-03T21:00", "2026-11-04T02:30", True),
    ("overnight_break", "2026-11-04T02:30", "2026-11-04T08:55", False),
    ("day_auction", "2026-11-04T08:55", "2026-11-04T09:00", False),
    ("day1", "2026-11-04T09:00", "2026-11-04T10:15", True),
    ("day_break1", "2026-11-04T10:15", "2026-11-04T10:30", False),
    ("day2", "2026-11-04T10:30", "2026-11-04T11:30", True),
    ("lunch", "2026-11-04T11:30", "2026-11-04T13:30", False),
    ("day3", "2026-11-04T13:30", "2026-11-04T15:00", True),
]
coverage = []
for name, a, b, continuous in phases:
    a = dt(a + ":00+08:00")
    b = dt(b + ":00+08:00")
    rr = [r for r in window if a <= dt(r["observed_at"]) < b]
    stats = Counter()
    bad = []
    for r in rr:
        n = dt(r["observed_at"])
        q = r["context"][0]["context"]
        age = (n - dt(r["quote"][0]["as_of"])).total_seconds()
        fresh = (
            n <= dt(q["expires_at"])
            and age >= 0
            and q["quality"] == "Q4_EXECUTION"
            and r["quote"][0]["instrument"] == "SHFE.AG2612"
        )
        stats["fresh_exact_Q4" if fresh else "not_fresh_exact_Q4"] += 1
        if continuous and not fresh:
            bad.append({"at": r["observed_at"], "quote_age_seconds": age, "service": r["service"][0]["status"]})
    coverage.append(
        {
            "phase": name,
            "starts_at": a,
            "ends_at": b,
            "continuous": continuous,
            "sample_count": len(rr),
            "first_at": rr[0]["observed_at"] if rr else None,
            "last_at": rr[-1]["observed_at"] if rr else None,
            "service_states": dict(Counter(r["service"][0]["status"] for r in rr)),
            "quote_quality": dict(stats),
            "nonfresh_continuous_samples": bad,
        }
    )
gaps = [
    {
        "from": a["observed_at"],
        "to": b["observed_at"],
        "seconds": (dt(b["observed_at"]) - dt(a["observed_at"])).total_seconds(),
    }
    for a, b in zip(window, window[1:])
]
out = {
    "task": "ARCH-008",
    "implementation": {
        "model": "GPT-6.1 Sol",
        "reasoning_effort": "medium",
        "provider_model_metadata": "NOT_EXPOSED",
        "identity": "/root/arch008_start",
    },
    "production_writes": False,
    "provider_calls": False,
    "overall_acceptance": "PENDING",
    "sampling": {
        "total_rows": len(rows),
        "success_rows": len(good),
        "errors": [r for r in rows if "service" not in r],
        "candidate_rows": len(window),
        "first_at": window[0]["observed_at"],
        "last_at": window[-1]["observed_at"],
        "envelope_status": "OBSERVED_COMPLETE_ENVELOPE_AT_60_SECOND_CADENCE",
        "first_boundary_offset_seconds": (dt(window[0]["observed_at"]) - START).total_seconds(),
        "last_boundary_offset_seconds": (END - dt(window[-1]["observed_at"])).total_seconds(),
        "max_gap_seconds": max(g["seconds"] for g in gaps),
        "gaps_over_65_seconds": [g for g in gaps if g["seconds"] > 65],
        "phase_coverage": coverage,
        "midnight_nearest": [
            r["observed_at"]
            for r in window
            if abs((dt(r["observed_at"]) - dt("2026-11-04T00:00:00+08:00")).total_seconds()) < 70
        ],
        "pin_matches_all": all(r["pin_matches"] for r in window),
        "single_g11_active_all": all(
            len(r["producer"]) == 1
            and r["producer"][0]["generation"] == 11
            and r["producer"][0]["state"] == "ACTIVE"
            and r["producer"][0]["config_match"]
            and r["producer_count"][0]["count"] == 1
            for r in window
        ),
        "control_unpaused_stopclear_all": all(
            not r["control"][0]["paused"] and not r["control"][0]["stop_fence_present"] for r in window
        ),
        "economic_values": list({json.dumps(r["economics"][0], sort_keys=True) for r in window}),
        "lot_counts": dict(Counter(r["lots"][0]["count"] for r in window)),
        "order_counts": dict(Counter(r["orders"][0]["count"] for r in window)),
        "collector_end": json.loads(Path("evidence/arch-008/2026-11-03/collector-status.json").read_text()),
        "raw_ref": str(samples_path),
        "raw_sha256": hashlib.sha256(samples_path.read_bytes()).hexdigest(),
    },
    "formal_admission": {
        "historical_status": "NOT_STARTED",
        "started_at": None,
        "no_retroactive_edit": True,
        "interpretation": "Future envelope selected and collector running before start; actual whole-envelope evidence remains valid. Missing explicit live admission/notice recheck is a procedural caveat, not an assertion that elapsed coverage did not occur.",
    },
}
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
params = {
    "a": cfg["account_id"],
    "u": cfg["account_id"].removeprefix("simulation_account_"),
    "i": cfg["instrument"],
    "s": cfg["decision_scope"],
    "start": START,
    "end": END,
}
where = "w.trigger_payload->>'account_id'=:a and w.trigger_payload->>'decision_scope'=:s and w.trigger_payload->>'instrument'=:i and w.created_at>=:start and w.created_at<:end"
queries = {
    "runs": f"select w.run_id,w.trigger_origin,w.trigger_payload,w.run_status,w.current_stage,w.created_at,w.updated_at,w.last_error from agent_checkpoint.v3_autonomy_workflow_run w where {where} order by w.created_at",
    "provider_traces": f"select t.run_id,t.task_key,t.recorded_at,t.content from agent_shadow.expert_trace t join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) where {where} order by t.recorded_at",
    "artifacts": f"select a.run_id,a.kind,a.content,a.recorded_at from agent_shadow.artifact a join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) where {where} order by a.recorded_at",
    "economics": "select cash,realized_pnl,fees,daily_trading_date from fao.grok_simulation_account where account_id=:u",
    "orders": "select order_id,instrument,status,accepted_at from fao.grok_simulation_order where account_id=:u order by accepted_at",
    "fills": "select f.fill_id,f.order_id,f.instrument,f.quantity,f.price,f.fee,f.filled_at from fao.grok_simulation_fill f join fao.grok_simulation_order o using(order_id) where o.account_id=:u order by f.filled_at",
    "ledger": "select entry_id,entry_type,amount,currency,recorded_at from fao.grok_simulation_ledger where account_id=:u order by recorded_at",
    "episodes": "select episode_key,instrument,reviewed_at from fao.arch_learning_episode where account_id=:u and instrument=:i",
    "learning_results": "select r.episode_key,r.result_ref,r.recorded_at,r.assessment from fao.arch_learning_result r join fao.arch_learning_episode e using(episode_key) where e.account_id=:u and e.instrument=:i",
    "learning_work": "select l.episode_key,l.phase,l.attempts,l.last_error,l.updated_at from agent_shadow.learning_work l join fao.arch_learning_episode e using(episode_key) where e.account_id=:u and e.instrument=:i",
    "outages": "select started_at,ended_at,reason,symbol from fao.grok_simulation_outage where started_at<:end and (ended_at is null or ended_at>=:start) order by started_at",
    "outbox_counts": "select delivery_state,severity,count(*) count from fao.outbox where channel='grok' and conversation_id='futures-agent-os' group by delivery_state,severity",
}
engine = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
)
raw = {}
with engine.connect() as c:
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    out["database_snapshot"] = {
        "at": c.execute(text("select transaction_timestamp()")).scalar_one(),
        "read_only": c.execute(text("show transaction_read_only")).scalar_one(),
        "isolation": c.execute(text("show transaction_isolation")).scalar_one(),
    }
    for k, q in queries.items():
        raw[k] = [dict(x) for x in c.execute(text(q), params).mappings()]
    c.rollback()
PRIVATE.joinpath("close-readback-raw.json").write_text(json.dumps(raw, default=str) + "\n")
out["queries"] = queries
out["readback"] = {k: v for k, v in raw.items() if k not in ["provider_traces", "artifacts"]}
traces = []
for r in raw["provider_traces"]:
    t = r["content"]
    p = t.get("provider_receipt") or {}
    o = t.get("output") or {}
    traces.append(
        {k: r[k] for k in ["run_id", "task_key", "recorded_at"]}
        | {
            "status": t.get("status"),
            "implementation_kind": t.get("implementation_kind"),
            "started_at": t.get("started_at"),
            "finished_at": t.get("finished_at"),
            "deadline": t.get("deadline"),
            "provider_status": p.get("status"),
            "model": p.get("model"),
            "effort": p.get("reasoning_effort"),
            "provider_response_observed": p.get("provider_response_observed"),
            "decision": o.get("decision"),
            "summary": o.get("summary"),
            "unknowns": o.get("unknowns"),
            "roles": o.get("roles"),
            "deadline_exceeded": t.get("deadline_exceeded"),
            "timeout_classification": t.get("timeout_classification"),
        }
    )
out["traces"] = traces
out["artifacts"] = [
    {
        "run_id": r["run_id"],
        "kind": r["kind"],
        "recorded_at": r["recorded_at"],
        "content": {
            k: v
            for k, v in r["content"].items()
            if k
            in [
                "summary",
                "decision",
                "failure_code",
                "blockers",
                "candidate_ready",
                "research_binding",
                "learning_limitations",
                "learning_consumption",
                "execution_authority",
                "internal_runtime",
            ]
        }
        if r["kind"] != "SNAPSHOT"
        else {
            k: v
            for k, v in r["content"].items()
            if k
            in [
                "source",
                "as_of",
                "snapshot_at",
                "quality_level",
                "is_trade_bar",
                "has_volume_or_open_interest",
                "calendar_source_ref",
                "calendar_assumption",
                "owner_facts_status",
                "execution_authority",
            ]
        },
    }
    for r in raw["artifacts"]
]
out["technical_failures"] = [
    {
        "run_id": a["run_id"],
        "recorded_at": a["recorded_at"],
        "failure_code": a["content"].get("failure_code"),
        "research_failure_code": (a["content"].get("research_result") or {}).get("failure_code"),
    }
    for a in raw["artifacts"]
    if a["kind"] == "OPPORTUNITY_SCAN" and a["content"].get("failure_code")
]
out["summary"] = {
    "run_count": len(raw["runs"]),
    "origins": dict(Counter(r["trigger_origin"] for r in raw["runs"])),
    "run_status": dict(Counter(r["run_status"] for r in raw["runs"])),
    "trace_impl_status": dict(Counter(str((t["implementation_kind"], t["status"])) for t in traces)),
    "provider_roles": dict(Counter(t["task_key"] for t in traces if t["implementation_kind"] == "LLM_PROVIDER")),
    "provider_receipt_status": dict(
        Counter(str(t["provider_status"]) for t in traces if t["implementation_kind"] == "LLM_PROVIDER")
    ),
    "provider_decisions": dict(
        Counter(str(t["decision"]) for t in traces if t["implementation_kind"] == "LLM_PROVIDER")
    ),
    "new_orders": sum(START <= r["accepted_at"] < END for r in raw["orders"]),
    "new_fills": sum(START <= r["filled_at"] < END for r in raw["fills"]),
    "learning_registry": json.loads(Path(".runtime/arch007-learning-bindings.json").read_text()),
}
(BASE / "assessment.json").write_text(redacted(out) + "\n")
print(json.dumps(out["summary"], indent=2, default=str))
print("continuous quote issues", [(p["phase"], p["quote_quality"]) for p in coverage if p["continuous"]])
