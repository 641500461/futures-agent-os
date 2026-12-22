"""Independent read-only current source and provider receipt verification."""

import json
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.decision.producer_fence import require_producer, legacy_research_enabled, LEGACY_PRODUCER
from futures_agent_os.shared_kernel import EntityId

RUN = "50b30610-77f7-51c2-a3fa-714165e23ddb"
config = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
engine = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with engine.connect() as c:
    read_only = c.execute(text("SHOW transaction_read_only")).scalar_one()
    workflow = dict(
        c.execute(text("SELECT * FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run"), {"run": RUN})
        .mappings()
        .one()
    )
    artifacts = {
        r["kind"]: r["content"]
        for r in c.execute(
            text("SELECT kind,content FROM agent_shadow.artifact WHERE run_id=:run"), {"run": RUN}
        ).mappings()
    }
    traces = {
        r["task_key"]: r["content"]
        for r in c.execute(
            text(
                "SELECT task_key,content FROM agent_shadow.expert_trace WHERE run_id=:run AND content->>'implementation_kind'='LLM_PROVIDER' AND content->>'status'='COMPLETED'"
            ),
            {"run": RUN},
        ).mappings()
    }
    pin = c.execute(
        text("SELECT content FROM agent_shadow.expert_trace WHERE run_id=:run AND task_key='arch007:producer-claim'"),
        {"run": RUN},
    ).scalar_one()
    snapshot = artifacts["SNAPSHOT"]
    original = dict(
        c.execute(
            text("SELECT * FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
            {"id": EntityId.parse(snapshot["source_event_ref"]).value},
        )
        .mappings()
        .one()
    )
    current_context = c.execute(
        text("SELECT payload FROM fao.grok_operator_context_by_instrument WHERE instrument='SHFE.AG2612'")
    ).scalar_one()
    latest = dict(
        c.execute(
            text(
                "SELECT e.snapshot_id,e.snapshot_sha256,e.event_time,e.available_time,e.processed_at,e.status,m.as_of,m.trading_date,m.instrument,m.bid_price,m.ask_price FROM fao.grok_simulation_market_event e JOIN fao.grok_simulation_market_mark m USING(snapshot_id) WHERE e.instrument='SHFE.AG2612' AND e.status='CONSUMED' ORDER BY m.consume_seq DESC LIMIT1".replace(
                    "LIMIT1", "LIMIT 1"
                )
            )
        )
        .mappings()
        .one()
    )
    service = dict(c.execute(text("SELECT * FROM fao.grok_simulation_service")).mappings().one())
    producer = dict(c.execute(text("SELECT * FROM fao.arch_producer_binding")).mappings().one())
    control = dict(c.execute(text("SELECT paused,stop_token FROM fao.grok_operator_control")).mappings().one())
    economics = dict(
        c.execute(text("SELECT cash,realized_pnl,fees,config_sha256 FROM fao.grok_simulation_account")).mappings().one()
    )
    counts = {
        t: c.execute(text("SELECT count(*) FROM fao.grok_simulation_" + t)).scalar_one()
        for t in ["lot", "order", "fill", "ledger"]
    }
    mandate = dict(
        c.execute(
            text("SELECT * FROM fao.simulation_autonomy_mandate WHERE mandate_id=:id AND version=:version"),
            {"id": config["mandate_id"], "version": config["mandate_version"]},
        )
        .mappings()
        .one()
    )
    binding = dict(
        c.execute(
            text("SELECT * FROM fao.autonomy_mode_binding WHERE binding_id=:id AND version=:version"),
            {"id": config["binding_id"], "version": config["binding_version"]},
        )
        .mappings()
        .one()
    )
    health = [
        dict(r)
        for r in c.execute(text("SELECT permits,recorded_at,valid_until_at FROM fao.autonomy_health_permit")).mappings()
    ]
    legacy_enabled = legacy_research_enabled(c)
    try:
        require_producer(
            c, EntityId.parse(config["account_id"]).value, config["strategy_ref"], None, route=LEGACY_PRODUCER
        )
    except ValueError as error:
        legacy_guard = str(error)
    else:
        legacy_guard = "UNEXPECTED_ACCEPT"
    now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
receipt_results = {}
for role, t in traces.items():
    profile = ExpertProfile(**t["profile"]["config"])
    identity = profile.payload()
    assert identity == t["profile"]
    replay = invoke(
        profile, t["input"], lambda request, receipt=t["provider_receipt"]: receipt, profile_payload=identity
    )
    assert replay["status"] == "COMPLETED" and replay["output"] == t["output"]
    receipt_results[role] = {
        "exact_current_identity": True,
        "frozen_receipt_replay": "COMPLETED",
        "input_sha_matches": digest(t["input"]) == t["input_sha256"],
        "same_original_snapshot": t["input"].get("snapshot") == snapshot if role == "main_select" else None,
        "model": t["provider_receipt"]["model"],
        "effort": t["provider_receipt"]["reasoning_effort"],
        "usage": t["provider_receipt"]["usage"],
    }
baseline = json.loads(Path("evidence/arch-007/2026-10-30/existing-account-economic-scope.json").read_text())
checks = {
    "read_only": read_only == "on",
    "natural_market_workflow": workflow["trigger_origin"] == "MARKET" and workflow["run_status"] == "DEFERRED",
    "three_actual_llm_roles": set(traces) == {"main_select", "market_regime", "main_synthesize"},
    "pin_not_counted_as_llm": pin["implementation_kind"] == "DETERMINISTIC_PRODUCER_FENCE",
    "pin_generation4": pin["producer_claim"]["generation"] == 4,
    "original_exact_consumed_source": original["status"] == "CONSUMED"
    and original["snapshot_sha256"] == snapshot["event_facts"]["snapshot_sha256"],
    "event_source_sha_matches": digest(snapshot["event_facts"]) == snapshot["source_event_sha256"],
    "original_source_available_at_cutoff": original["available_time"]
    <= __import__("datetime").datetime.fromisoformat(snapshot["snapshot_at"]),
    "latest_ag_fresh": latest["instrument"] == "SHFE.AG2612" and 0 <= (now - latest["as_of"]).total_seconds() <= 30,
    "service_running_fresh": service["status"] == "RUNNING"
    and 0 <= (now - service["heartbeat_at"]).total_seconds() <= 10,
    "typed_context_q4": current_context["quality"] == "Q4_EXECUTION" and current_context["instrument"] == "SHFE.AG2612",
    "producer_g4_shadow": producer["generation"] == 4
    and producer["state"] == "SHADOW"
    and producer["producer_id"] == "internal-main",
    "account_paused": control["paused"] and control["stop_token"] is None,
    "current_mandate_mode": mandate["status"] == "ACTIVE"
    and binding["binding_status"] == "ACTIVE"
    and mandate["expires_at"] > now
    and binding["expires_at"] > now,
    "economics_unchanged": all(str(economics[k]) == baseline[k] for k in economics),
    "zero_new_orders_fills": counts == {"lot": 0, "order": 2, "fill": 2, "ledger": 3},
    "legacy_route_readonly_guard_rejects": not legacy_enabled and legacy_guard == "PRODUCER_FENCE_STALE",
}
out = {
    "scope": "Independent actual installed current natural MARKET Main episode, read-only facts and frozen receipt replay, no new model calls",
    "observed_at": str(now),
    "run_id": RUN,
    "checks": checks,
    "receipts": receipt_results,
    "original_source": {
        k: original[k]
        for k in ["snapshot_id", "snapshot_sha256", "event_time", "available_time", "processed_at", "status"]
    },
    "current_ag_quote": latest,
    "current_context": current_context,
    "service": service,
    "producer": producer,
    "control": control,
    "economics": economics,
    "business_counts": counts,
    "jit_health": health,
    "health_note": "False is expected when no complete intent admitted; no arbitrary true publication used",
    "research_facts_gap": {
        "portfolio_facts_present": "portfolio_facts" in snapshot,
        "risk_facts_present": "risk_facts" in snapshot,
        "effect": "Current full-plan guard requires both; no real reader path found yet, root/implementation clarification pending",
    },
    "verdict": "ACTUAL_CURRENT_Q4_AND_MAIN_PROVEN; OWNER_RESEARCH_FACTS_ASSEMBLY_GAP_PENDING; NO_RESUME_PERMISSION",
    "task_complete": False,
}
Path("evidence/arch-007/review/current-market-main-readonly-review.json").write_text(
    json.dumps(out, indent=2, default=str) + "\n"
)
assert all(checks.values()), checks
print(checks)
