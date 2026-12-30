"""Read-only field diagnosis; replay saved receipts, never call a model.

Reproduce from repository root with:
  .venv/bin/python evidence/arch-008/2026-11-18/morning-analysis-diagnosis/readback.py
The fixed 09:00–10:00 CST window is bounded by the actual transaction cutoff.
"""

from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration import arch_experts as experts
from futures_agent_os.channel_gateway.lh_i_operator_overview import validate_config


config = json.loads(Path(".runtime/maint004/installed.json").read_text())
validate_config(config)
engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", hide_parameters=True)
with engine.connect() as connection, connection.begin():
    connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    connection.execute(text("SET LOCAL statement_timeout='10s'"))

    def rows(sql, params=None):
        return [dict(row) for row in connection.execute(text(sql), params or {}).mappings()]

    meta = rows("SELECT transaction_timestamp() cutoff,current_setting('transaction_read_only') read_only")[0]
    params = {
        "account": config["account_id"].removeprefix("simulation_account_"),
        "typed": config["account_id"],
        "scope": config["decision_scope"],
        "config": config["config_version"],
        "start": "2026-11-18T09:00:00+08:00",
        "end": "2026-11-18T10:00:00+08:00",
    }
    producer = rows(
        "SELECT producer_id,config_version,generation,state FROM fao.arch_producer_binding "
        "WHERE account_id::text=:account AND decision_scope=:scope",
        params,
    )
    assert len(producer) == 1 and producer[0]["producer_id"] == "internal-main"
    assert producer[0]["config_version"] == params["config"]
    params["generation"] = str(producer[0]["generation"])
    calls = rows(
        """
      SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'instrument' instrument,
             t.task_key,t.recorded_at,t.content_sha256,t.content
      FROM agent_checkpoint.v3_autonomy_workflow_run r JOIN agent_shadow.expert_trace t USING(run_id)
      WHERE r.created_at>=CAST(:start AS timestamptz) AND r.created_at<CAST(:end AS timestamptz)
        AND r.trigger_payload->>'account_id' IN (:account,:typed)
        AND r.trigger_payload->>'decision_scope'=:scope
        AND upper(r.trigger_payload->>'instrument') IN ('DCE.LH2701','DCE.I2701')
        AND t.content->>'implementation_kind'='LLM_PROVIDER'
        AND EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
          AND pc.task_key='arch007:producer-claim'
          AND pc.content->'producer_claim'->>'config_version'=:config
          AND pc.content->'producer_claim'->>'generation'=:generation
          AND pc.content->'producer_claim'->>'producer_id'='internal-main')
      ORDER BY r.created_at,t.recorded_at
    """,
        params,
    )
    control = rows("SELECT paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton")
    economics = rows(
        """
      SELECT 'orders' kind,count(*) n,max(accepted_at) latest_at FROM fao.grok_simulation_order
        WHERE account_id::text=:account AND upper(instrument) IN ('DCE.LH2701','DCE.I2701')
      UNION ALL SELECT 'fills',count(*),max(f.filled_at) FROM fao.grok_simulation_fill f
        JOIN fao.grok_simulation_order o USING(order_id)
        WHERE o.account_id::text=:account AND upper(f.instrument) IN ('DCE.LH2701','DCE.I2701')
      UNION ALL SELECT 'lots',count(*),NULL FROM fao.grok_simulation_lot WHERE account_id::text=:account
    """,
        params,
    )


def size(value):
    return len(experts.canonical(value).encode())


counts = Counter()
synthesis = []
strategies = []
for row in calls:
    trace = row["content"]
    counts[(row["task_key"], trace["status"], trace.get("failure_code"))] += 1
    entry = {key: row[key] for key in ("run_id", "instrument", "task_key", "recorded_at", "content_sha256")}
    context = trace["input"]
    snapshot = context["snapshot"]
    if row["task_key"] == "strategy":
        reference = snapshot.get("proposal_reference_inputs", {})
        output = trace.get("output") or {}
        strategies.append(
            {
                **entry,
                "status": trace["status"],
                "decision": output.get("decision"),
                "summary": output.get("summary"),
                "data_assessment": context.get("strategy_data_assessment"),
                "reference_status": reference.get("reference", {}).get("status"),
                "governed_cost_status": reference.get("governed_simulation", {}).get("calculation_status"),
                "vendor_cost_status": reference.get("vendor_baseline", {}).get("calculation_status"),
                "protection_capabilities_present": bool(reference.get("protection_capabilities")),
                "slippage": reference.get("slippage"),
            }
        )
    if row["task_key"] != "main_synthesize":
        continue
    entry.update(
        {
            key: trace.get(key)
            for key in ("status", "failure_code", "started_at", "finished_at", "budget", "timeout_provenance")
        }
    )
    entry["input_bytes"] = size(context)
    entry["snapshot_field_bytes"] = sorted(
        [(key, size(value)) for key, value in snapshot.items()], key=lambda pair: -pair[1]
    )[:6]
    receipt = trace.get("provider_receipt")
    if receipt:
        entry["receipt"] = {
            key: receipt.get(key) for key in ("status", "usage", "latencyMs", "timed_out", "model", "reasoning_effort")
        }
        errors = []

        def observe(frame, event, arg):
            if event == "exception" and frame.f_code.co_filename == experts.__file__ and isinstance(arg[1], ValueError):
                errors.append({"function": frame.f_code.co_name, "line": frame.f_lineno, "error": str(arg[1])})
            return observe

        sys.settrace(observe)
        try:
            replay = experts.invoke(
                experts.ExpertProfile(**trace["profile"]["config"]),
                context,
                lambda request: receipt,
                profile_payload=trace["profile"],
                timeout_seconds=trace["budget"]["wall_seconds"],
            )
        finally:
            sys.settrace(None)
        entry["offline_saved_receipt_replay"] = {
            "status": replay.get("status"),
            "failure_code": replay.get("failure_code"),
            "errors": errors,
        }
    synthesis.append(entry)

report = {
    "task": "ARCH-008",
    "status": "READ_ONLY_DIAGNOSIS_COMPLETE_NO_REPAIR",
    "overall_ARCH008": "IN_PROGRESS/PENDING",
    "meta": meta,
    "window": {"start": params["start"], "end": params["end"]},
    "producer": producer,
    "control": control,
    "historical_account_economics": economics,
    "call_counts": [
        {"role": role, "status": status, "failure_code": failure, "count": count}
        for (role, status, failure), count in sorted(counts.items(), key=str)
    ],
    "synthesis": synthesis,
    "strategies": strategies,
    "validator": {"path": experts.__file__, "sha256": hashlib.sha256(Path(experts.__file__).read_bytes()).hexdigest()},
    "findings": [
        "09:16 I synthesis hit a local transport timer while waiting for turn notification; no completed receipt. Provider-side root cause is not observed.",
        "09:30,09:40,09:50 both synthesis calls have completed provider receipts but exceed the governed 32000 total-token cap. Saved receipts reproduce ValueError at the token validator.",
        "The largest current model-view field is historical trade_review_inputs, followed by quote window and proposal reference. Byte sizes are not exact per-field token counts.",
        "The existing model-view compaction handles native research fields; these quote-only snapshots retain historical trade review envelopes.",
        "Actual natural Strategy calls contain persisted references, governed costs and protection capability facts. Missing supported direction or stop/exit intent is distinct from missing parameter delivery.",
        "Subsequent selection/Strategy completion does not prove synthesis recovery. No forced candidate, relaxed budget, live model request, service/control mutation or external message was performed.",
    ],
    "next_repair": "Compact repeated model input with full source references and required review facts preserved; reserve output room under the existing token cap and classify budget failures precisely. Validate saved receipt replays and governed qualification/release before deployment.",
    "execution": {
        "actual_model": "NOT_EXPOSED",
        "reasoning_effort": "NOT_EXPOSED",
        "independent_reviewer": None,
        "behavioral_changes": False,
        "live_model_calls": 0,
        "production_writes": 0,
    },
}
engine.dispose()
target = Path(__file__).with_name("readback.json")
target.write_text(json.dumps(report, ensure_ascii=False, default=str, indent=2) + "\n")
print(
    json.dumps(
        {"report": str(target), "cutoff": str(meta["cutoff"]), "call_counts": report["call_counts"]}, ensure_ascii=False
    )
)
