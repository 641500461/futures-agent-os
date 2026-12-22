"""Reproduce the bounded LH/I diagnostic using one read-only DB snapshot.

Run from the repository root:
  .venv/bin/python evidence/arch-008/2026-11-17/no-candidate-diagnosis/readback.py
No model, order, control, external service, or runtime configuration is invoked.
"""

import json
from collections import Counter
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.lh_i_operator_overview import validate_config


def parameter_paths(value, path=""):
    """Locate numeric rule/cost parameter names, excluding historical reviews."""
    result = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "trade_review_inputs":
                continue
            location = f"{path}.{key}"
            if any(
                word in key.lower()
                for word in (
                    "fee",
                    "commission",
                    "multiplier",
                    "tick_size",
                    "slippage",
                    "contract_rule",
                    "margin_ratio",
                )
            ):
                result.append(location)
            result.extend(parameter_paths(item, location))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            result.extend(parameter_paths(item, f"{path}[{index}]"))
    return result


config = json.loads(Path(".runtime/maint004/installed.json").read_text())
validate_config(config)
engine = create_engine(
    "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp",
    hide_parameters=True,
)
with engine.connect() as connection, connection.begin():
    connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    connection.execute(text("SET LOCAL statement_timeout='10s'"))

    def rows(sql, params=None):
        return [dict(row) for row in connection.execute(text(sql), params or {}).mappings()]

    meta = rows(
        "SELECT transaction_timestamp() cutoff, current_database() database, "
        "current_setting('transaction_read_only') read_only, "
        "current_setting('transaction_isolation') isolation"
    )[0]
    params = {
        "account": config["account_id"].removeprefix("simulation_account_"),
        "typed": config["account_id"],
        "scope": config["decision_scope"],
        "config": config["config_version"],
        "start": "2026-11-17T00:00:00+08:00",
        "end": "2026-11-18T00:00:00+08:00",
    }
    producer = rows(
        "SELECT producer_id,config_version,generation,state FROM "
        "fao.arch_producer_binding WHERE account_id::text=:account "
        "AND decision_scope=:scope",
        params,
    )
    assert len(producer) == 1 and producer[0]["producer_id"] == "internal-main"
    assert producer[0]["config_version"] == params["config"]
    params["generation"] = str(producer[0]["generation"])
    calls = rows(
        """
        SELECT r.run_id,r.created_at,r.trigger_origin,
               r.trigger_payload->>'instrument' instrument,
               t.recorded_at,t.content_sha256,t.content
        FROM agent_checkpoint.v3_autonomy_workflow_run r
        JOIN agent_shadow.expert_trace t USING(run_id)
        WHERE t.task_key='strategy'
          AND r.trigger_payload->>'account_id' IN (:account,:typed)
          AND r.trigger_payload->>'decision_scope'=:scope
          AND upper(r.trigger_payload->>'instrument') IN ('DCE.LH2701','DCE.I2701')
          AND r.created_at>=CAST(:start AS timestamptz)
          AND r.created_at<CAST(:end AS timestamptz)
          AND EXISTS (
            SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
              AND pc.task_key='arch007:producer-claim'
              AND pc.content->'producer_claim'->>'producer_id'='internal-main'
              AND pc.content->'producer_claim'->>'account_id'=:account
              AND pc.content->'producer_claim'->>'decision_scope'=:scope
              AND pc.content->'producer_claim'->>'config_version'=:config
              AND pc.content->'producer_claim'->>'generation'=:generation)
        ORDER BY t.recorded_at,r.run_id
    """,
        params,
    )
    counts = Counter(
        (row["instrument"], row["content"].get("output", {}).get("decision"), row["content"].get("status"))
        for row in calls
    )
    latest = {}
    for row in calls:
        trace = row["content"]
        inp = trace["input"]
        snapshot = inp["snapshot"]
        latest[row["instrument"]] = {
            **{key: row[key] for key in ("run_id", "created_at", "trigger_origin", "recorded_at", "content_sha256")},
            "input_sha256": trace["input_sha256"],
            "snapshot_keys": sorted(snapshot),
            "parameter_paths_excluding_historical_trade_reviews": parameter_paths(inp),
            "data_assessment": inp.get("strategy_data_assessment"),
            "quote_window_status": snapshot.get("research_quote_window", {}).get("status"),
            "quote_window_samples": len(snapshot.get("research_quote_window", {}).get("records", [])),
            "profile_config": trace["profile"]["config"],
            "tool_calls": trace["tool_calls"],
            "output": trace.get("output"),
        }
    control = rows("SELECT paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton")
    economics = rows(
        """
        SELECT 'orders' kind,count(*) n FROM fao.grok_simulation_order
          WHERE account_id::text=:account AND upper(instrument) IN ('DCE.LH2701','DCE.I2701')
        UNION ALL SELECT 'fills',count(*) FROM fao.grok_simulation_fill f
          JOIN fao.grok_simulation_order o USING(order_id)
          WHERE o.account_id::text=:account AND upper(f.instrument) IN ('DCE.LH2701','DCE.I2701')
        UNION ALL SELECT 'lots',count(*) FROM fao.grok_simulation_lot WHERE account_id::text=:account
    """,
        params,
    )

report = {
    "task": "ARCH-008",
    "status": "READ_ONLY_DIAGNOSIS_COMPLETE_REPAIR_NOT_IMPLEMENTED",
    "meta": meta,
    "producer": producer,
    "control": control,
    "observed_calls": len(calls),
    "call_counts": [
        dict(instrument=i, decision=d, status=s, count=n) for (i, d, s), n in sorted(counts.items(), key=str)
    ],
    "latest_strategy_calls": latest,
    "historical_account_economics": economics,
    "findings": [
        "The quote-only DATA_SUFFICIENT assessment does not certify complete rule/cost inputs or strategy edge.",
        "Latest actual Strategy requests lack current fee schedules, tick size, multiplier and slippage parameters; cumulative paid fees and historical trade reviews are not current applicable fee parameters.",
        "The selected profile has an empty tool environment and no tool calls; absent request facts cannot be fetched by Strategy.",
        "Latest Strategy outputs also cite conflicting directional observations and unsupported stop/exit thresholds. Missing rule/cost inputs are not proven to be the sole cause of zero candidates.",
        "Existing simulation execution loads contract rules, but its proposal-analysis input does not project those current parameters. Fix proposal input provenance/coverage before interpreting repeated deferrals as only lack of market opportunity.",
    ],
    "next_repair": "Project exact-contract PIT rule/cost/protection-capability facts into proposal analysis, preserve explicit unknown slippage, test monetary conversions and missing/stale/mismatched inputs, independently review and qualify before controlled deployment. Owner retains execution-time revalidation. No forced candidate or new economic strategy.",
    "limits": [
        "Initial diagnostic query incorrectly expected account_id on fill; its read-only transaction rolled back. Corrected query joins fill to its canonical order for account scope.",
        "Only persisted current-config/generation Strategy traces on the stated civil date as of cutoff; not a full trading-day or continuous quote observation.",
        "Historical orders/fills belong to the exact account/instruments; not attributed to this Main generation's natural performance.",
        "No production mutation, new model call, external message, simulated order or background watcher.",
        "No behavioral implementation/test or independent review claimed; overall ARCH-008 remains IN_PROGRESS/PENDING.",
    ],
    "execution": {
        "diagnostic_executor": "Codex root",
        "actual_model": "NOT_EXPOSED",
        "reasoning_effort": "NOT_EXPOSED",
        "independent_reviewer": None,
        "model_escalation": False,
    },
}
engine.dispose()
target = Path(__file__).with_name("readback.json")
target.write_text(json.dumps(report, ensure_ascii=False, default=str, indent=2) + "\n")
print(
    json.dumps(
        {"report": str(target), "observed_calls": len(calls), "counts": report["call_counts"]}, ensure_ascii=False
    )
)
