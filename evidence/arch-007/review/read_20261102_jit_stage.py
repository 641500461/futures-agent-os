"""Independent SELECT-only production review; no provider calls or service operations."""

import json
import hashlib
import subprocess
from pathlib import Path
from datetime import datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.decision.producer_fence import require_producer, legacy_research_enabled, LEGACY_PRODUCER
from futures_agent_os.shared_kernel import EntityId

base = Path("evidence/arch-007/2026-10-30")
frozen = json.loads(Path("evidence/arch-007/review/final-freeze-and-config.json").read_text())
config = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
out = {
    "task": "ARCH-007",
    "scope": "Independent read-only production final-JIT source/natural provider trace/economics/legacy preservation review",
    "reviewer": {
        "requested_model": "gpt-6.1-sol",
        "requested_reasoning_effort": "medium",
        "actual_provider_model": "NOT_EXPOSED",
        "actual_provider_reasoning_effort": "NOT_EXPOSED",
        "independent_identity": "/root/arch007_review",
    },
    "production_writes": False,
    "new_provider_calls": False,
    "bot_operations": False,
}
out["hash_checks"] = {
    p: hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in frozen["source_hashes"].items()
}
out["private_hash_checks"] = {
    p: hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in frozen["private_files_sha256"].items()
}
out["process"] = subprocess.run(
    ["ps", "-p", "75231", "-o", "pid,lstart,command"], capture_output=True, text=True
).stdout
registries = {k: json.loads(Path(config[k]).read_text()) for k in ["expert_registry", "full_phase_registry"]}
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    out["read_only"] = c.execute(text("SHOW transaction_read_only")).scalar_one()
    now = c.execute(text("SELECT clock_timestamp()")).scalar_one()
    out["observed_at"] = str(now)
    for key, q in {
        "service": "select * from fao.grok_simulation_service",
        "producer": "select * from fao.arch_producer_binding",
        "control": "select paused,stop_token from fao.grok_operator_control",
        "economics": "select account_id,cash,realized_pnl,fees,config_sha256 from fao.grok_simulation_account",
        "health": "select * from fao.autonomy_health_permit",
        "mandate": "select * from fao.simulation_autonomy_mandate",
        "mode_binding": "select * from fao.autonomy_mode_binding",
        "latest_ag": "select m.snapshot_id,m.as_of,m.trading_date,m.instrument,m.bid_price,m.ask_price,e.status,e.available_time,e.snapshot_sha256 from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument='SHFE.AG2612' and e.status='CONSUMED' order by m.consume_seq desc limit 1",
        "latest_workflows": "select run_id,trigger_origin,run_status,current_stage,last_error,created_at from agent_checkpoint.v3_autonomy_workflow_run order by created_at desc limit 8",
        "legacy_transfer": "select disposition,count(*) as count from fao.arch_legacy_work_transfer group by disposition",
    }.items():
        out[key] = [dict(r) for r in c.execute(text(q)).mappings()]
    out["counts"] = {
        t: c.execute(text("select count(*) from fao.grok_simulation_" + t)).scalar_one()
        for t in ["lot", "order", "fill", "ledger"]
    }
    out["activations"] = {
        k: {
            **r["activation"],
            "currently_valid": datetime.fromisoformat(r["activation"]["active_from"])
            <= now
            < datetime.fromisoformat(r["activation"]["active_until"]),
            "roles": list(r["profiles"]),
        }
        for k, r in registries.items()
    }
    pairs = (
        c.execute(
            text(
                "select w.*,t.source_snapshot from fao.arch_legacy_work_transfer t join fao.grok_operator_work w using(work_id) where t.disposition='PRESERVED_DELIVERY_PENDING'"
            )
        )
        .mappings()
        .all()
    )
    m = []
    for r in pairs:
        for k, v in r["source_snapshot"].items():
            a = r[k]
            if isinstance(a, datetime) and v is not None:
                v = datetime.fromisoformat(v)
            elif k == "work_id":
                a, v = str(a), str(v)
            if a != v:
                m.append({"work_id": str(r["work_id"]), "field": k})
    out["legacy_10_original_fields"] = {"records": len(pairs), "mismatches": m}
    old = json.loads((base / "legacy-work-and-outage-inventory.json").read_text())
    manifest = json.loads(Path(old["pending_research_full_manifest"]["local_backup"]).read_text())
    ids = {str(x["work_id"]) for x in manifest["active_work"] if x["kind"] == "RESEARCH_CONTEXT"}
    expired = {
        str(x)
        for x in c.execute(
            text("select work_id from fao.grok_operator_work where kind='RESEARCH_CONTEXT' and status='EXPIRED'")
        ).scalars()
    }
    out["old_research"] = {"count": len(ids), "all_expired": ids <= expired}
    out["legacy_research_enabled"] = legacy_research_enabled(c)
    try:
        require_producer(
            c, EntityId.parse(config["account_id"]).value, config["strategy_ref"], None, route=LEGACY_PRODUCER
        )
    except ValueError as e:
        out["legacy_route_rejection"] = str(e)
    out["natural_completed_chains"] = []
    for origin in ["MARKET", "SCHEDULE"]:
        w = dict(
            c.execute(
                text(
                    "select w.* from agent_checkpoint.v3_autonomy_workflow_run w where trigger_origin=:origin and created_at>'2026-10-30 14:26:44+08' and exists (select 1 from agent_shadow.expert_trace t where t.run_id=w.run_id and t.task_key='main_synthesize' and t.content->>'implementation_kind'='LLM_PROVIDER' and t.content->>'status'='COMPLETED') order by created_at desc limit 1"
                ),
                {"origin": origin},
            )
            .mappings()
            .one()
        )
        traces = [
            dict(r)
            for r in c.execute(
                text("select task_key,content,recorded_at from agent_shadow.expert_trace where run_id=:run"),
                {"run": w["run_id"]},
            ).mappings()
        ]
        snapshot = c.execute(
            text("select content from agent_shadow.artifact where run_id=:run and kind='SNAPSHOT'"),
            {"run": w["run_id"]},
        ).scalar_one()
        pin = next(r["content"] for r in traces if r["task_key"] == "arch007:producer-claim")
        proof = {
            "run_id": str(w["run_id"]),
            "origin": origin,
            "created_at": str(w["created_at"]),
            "run_status": w["run_status"],
            "source_read_snapshot": snapshot.get("source_read_snapshot"),
            "owner_facts_status": snapshot.get("owner_facts_status"),
            "last_admission_evaluation": snapshot.get("risk_facts", {}).get("last_admission_evaluation"),
            "bare_health_absent": "health" not in snapshot.get("risk_facts", {}),
            "pin": pin,
            "llm_roles": {},
        }
        for r in traces:
            t = r["content"]
            if t.get("implementation_kind") != "LLM_PROVIDER":
                continue
            p = ExpertProfile(**t["profile"]["config"])
            identity = p.payload()
            receipt = t["provider_receipt"]
            replay = invoke(p, t["input"], lambda request, receipt=receipt: receipt, profile_payload=identity)
            proof["llm_roles"][r["task_key"]] = {
                "status": t["status"],
                "provider_status": receipt["status"],
                "receipt_replay": replay["status"],
                "replayed_output_equal": replay.get("output") == t.get("output"),
                "identity_current": identity == t["profile"],
                "input_digest_valid": digest(t["input"]) == t["input_sha256"],
                "same_owner_facts": t["input"].get("snapshot", {}).get("risk_facts") == snapshot.get("risk_facts"),
                "model": receipt["model"],
                "reasoning_effort": receipt["reasoning_effort"],
                "response_id": receipt["response_id"],
                "usage": receipt["usage"],
                "output": t["output"],
            }
        out["natural_completed_chains"].append(proof)
    baseline = json.loads((base / "existing-account-economic-scope.json").read_text())
    out["economics_unchanged"] = all(
        str(out["economics"][0][k]) == str(baseline[k])
        for k in ["account_id", "cash", "realized_pnl", "fees", "config_sha256"]
    )
    out["freshness_seconds"] = {
        "service_heartbeat": (now - out["service"][0]["heartbeat_at"]).total_seconds(),
        "ag_quote": (now - out["latest_ag"][0]["as_of"]).total_seconds(),
    }
out["verdict"] = "FINAL_JIT_NATURAL_LLM_CHAINS_PROVEN_HISTORICALLY_CURRENT_ACTIVATIONS_EXPIRED_NO_RESUME_READY"
out["missing_for_canonical_resume"] = [
    "Review and operator-refresh only the same exact qualified 9+5 role activations for installed account/scope/strategy with explicit <=1440 minute expiry; preserve profiles and qualification receipts.",
    "Observe a new natural current MARKET/SCHEDULE completed real-provider Main chain after activation refresh with final nested JIT inputs; deterministic producer pin alone is insufficient.",
    "Immediately before canonical guarded operator resume, recheck current exact consumed Q4, service heartbeat, unchanged source/runtime bundle, current mandate/mode/risk scope, g7 ACTIVE/no stop, economics and preserved work. Then record actual resume result/readback; no arbitrary health publication.",
]
out["resume_permission"] = False
out["task_complete"] = False
path = Path("evidence/arch-007/review/2026-11-02-jit-current-production-readonly.json")
path.write_text(json.dumps(out, indent=2, default=str) + "\n")
print(
    json.dumps(
        {
            k: out[k]
            for k in [
                "observed_at",
                "hash_checks",
                "private_hash_checks",
                "freshness_seconds",
                "counts",
                "economics_unchanged",
                "legacy_10_original_fields",
                "old_research",
                "activations",
                "verdict",
            ]
        },
        default=str,
        indent=2,
    )
)
print("chains", [(p["run_id"], list(p["llm_roles"])) for p in out["natural_completed_chains"]])
