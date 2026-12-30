"""Independent deployed-stage review. SELECT-only database; frozen-receipt replay, no provider calls."""

import os
import json
import hashlib
import subprocess
import time
import plistlib
from pathlib import Path
from datetime import datetime, timedelta
from unittest.mock import patch
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, ExpertRegistry, invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff
from futures_agent_os.agent_orchestration.runtime_versions import runtime_manifest
from futures_agent_os.decision.producer_fence import require_producer, LEGACY_PRODUCER, legacy_research_enabled
from futures_agent_os.shared_kernel import EntityId

B = Path("evidence/arch-007/2026-11-03")
prior = Path("evidence/arch-007/2026-11-02")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
checks = {}
reg = json.loads(Path(cfg["expert_registry"]).read_text())
binary = next(iter(reg["profiles"].values()))["config"]["runner_binary"]
start = time.monotonic()
version = subprocess.check_output([binary, "--version"], text=True, timeout=15).strip()
elapsed = time.monotonic() - start
real_check_output = subprocess.check_output


def observed_version(args, *a, **kw):
    if args == [binary, "--version"]:
        return version
    return real_check_output(args, *a, **kw)


o = {
    "task": "ARCH-007",
    "reviewer": {
        "configured_model": "gpt-6.1-sol",
        "configured_reasoning_effort": "medium",
        "identity": "/root/arch007_final_review",
        "actual_provider_model": "NOT_EXPOSED",
        "actual_provider_effort": "NOT_EXPOSED",
    },
    "production_writes": False,
    "new_provider_calls": False,
    "runner_observation": {
        "binary": binary,
        "version": version,
        "elapsed_seconds": elapsed,
        "timeout": 15,
        "method": "Single real --version observation reused for exact payload hash recomputation. Product two-second guard unchanged.",
    },
    "checks": checks,
}
frozen = json.loads((prior / "continuous-activation-source-hashes.json").read_text())
checks["source49_frozen_exact"] = len(frozen) == 49 and all(
    hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in frozen.items()
)
verify = json.loads((prior / "continuous-activation-candidate-verification.json").read_text())
checks["candidate5_frozen_exact"] = all(
    hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in verify["candidate_files_sha256"].items()
)
checks["three_installed_candidate_bytes_exact"] = (
    all(
        Path(cfg[k]).read_bytes() == (prior / n).read_bytes()
        for k, n in [
            ("expert_registry", "expert-profiles-continuous-candidate.json"),
            ("full_phase_registry", "full-phase-profiles-continuous-candidate.json"),
        ]
    )
    and Path(".runtime/arch007-installed-runtime.json").read_bytes()
    == (prior / "installed-runtime-continuous-candidate.json").read_bytes()
)
checks["calendar_exact_simulation_only"] = (
    hashlib.sha256(Path(cfg["calendar_file"]).read_bytes()).hexdigest() == cfg["calendar_sha256"]
    and cfg["real_routing_enabled"] is False
)
ps = subprocess.check_output(["ps", "-axo", "pid=,command="], text=True)
workers = {}
for kind, label, needle in [
    ("main", "com.qiu.futures-agent-os.simulation", "scripts/run_grok_simulation_service.py"),
    ("learning", "sg.fao.arch007.learning", "scripts/run_arch007_learning_daemon.py"),
    ("delivery", "sg.fao.arch007.delivery", "scripts/run_arch_grok_channel.py"),
]:
    p = Path.home() / "Library/LaunchAgents" / f"{label}.plist"
    pl = plistlib.loads(p.read_bytes())
    state = subprocess.check_output(["launchctl", "print", f"gui/{os.getuid()}/{label}"], text=True)
    pid = next(int(x.strip().split(" = ")[1]) for x in state.splitlines() if x.strip().startswith("pid = "))
    cmd = subprocess.check_output(["ps", "-ww", "-p", str(pid), "-o", "lstart=,args="], text=True)
    matches = [x for x in ps.splitlines() if needle in x and "python" in x and "independent_read_current" not in x]
    workers[kind] = {"pid": pid, "actual": cmd, "matching_processes": matches, "plist_args": pl["ProgramArguments"]}
    checks[kind + "_unique_actual_worker"] = len(matches) == 1 and str(pid) in matches[0] and needle in cmd
    if kind == "delivery":
        checks["delivery_current_config_correct_bot"] = (
            cfg["config_version"] in cmd and "8315d4a6-5a65-4035-9b0b-80bde801988f" in cmd
        )
    else:
        checks[kind + "_installed_runtime_path"] = "arch007-installed-runtime.json" in cmd
    o["workers"] = workers
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with patch("subprocess.check_output", side_effect=observed_version), E.connect() as c:

    def rows(q, params={}):
        return [dict(r) for r in c.execute(text(q), params).mappings()]

    def one(q, params={}):
        return rows(q, params)[0]

    now = c.execute(text("select clock_timestamp()")).scalar_one()
    o["observed_at"] = str(now)
    checks["readonly"] = c.execute(text("show transaction_read_only")).scalar_one() == "on"
    for key, q in {
        "service": "select * from fao.grok_simulation_service",
        "producer": "select * from fao.arch_producer_binding",
        "control": "select paused,stop_token from fao.grok_operator_control",
        "economics": "select account_id,cash,realized_pnl,fees,config_sha256 from fao.grok_simulation_account",
        "mandate": "select * from fao.simulation_autonomy_mandate where mandate_id=:m order by version desc limit 1",
        "mode_binding": "select * from fao.autonomy_mode_binding where binding_id=:b order by version desc limit 1",
    }.items():
        o[key] = one(q, {"m": cfg["mandate_id"], "b": cfg["binding_id"]})
    checks["single_producer_newconfig"] = (
        len(rows("select * from fao.arch_producer_binding")) == 1
        and o["producer"]["config_version"] == cfg["config_version"]
        and o["producer"]["producer_id"] == "internal-main"
    )
    o["authority_validation"] = authority_cutoff(
        c, cfg, o["mandate"]["expires_at"], now, cfg["qualified_run_versions"][0]
    )
    checks["same_authority_ids_active_canonical_cutoff"] = (
        o["mandate"]["status"] == "ACTIVE"
        and o["mode_binding"]["binding_status"] == "ACTIVE"
        and o["mandate"]["expires_at"] == o["mode_binding"]["expires_at"]
    )
    o["roles"] = {}
    for kind, cls in [("expert_registry", ExpertRegistry), ("full_phase_registry", FullPhaseRegistry)]:
        r = json.loads(Path(cfg[kind]).read_text())
        checks[kind + "_continuous_cutoff"] = (
            datetime.fromisoformat(r["activation"]["active_until"]) == o["mandate"]["expires_at"]
        )
        checks[kind + "_profiles_receipts_unchanged"] = (
            r["profiles"]
            == json.loads(
                (
                    prior
                    / (
                        "expert-profiles-current-runner.json"
                        if kind == "expert_registry"
                        else "full-phase-profiles-current-runner.json"
                    )
                ).read_text()
            )["profiles"]
        )
        for role in r["profiles"]:
            for tag, when in [("current", now), ("future", now + timedelta(days=2))]:
                try:
                    if kind == "expert_registry":
                        cls(Path(cfg[kind])).resolve(
                            role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, when
                        )
                    else:
                        cls(Path(cfg[kind])).resolve(
                            role,
                            account_id=cfg["account_id"],
                            decision_scope=cfg["decision_scope"],
                            strategy_ref=cfg["strategy_ref"],
                            now=when,
                        )
                    valid = True
                except Exception as e:
                    valid = False
                    o["roles"][kind + ":" + role + ":" + tag] = str(e)
                checks[kind + ":" + role + ":" + tag] = valid
    checks["runtime_bundle_exact"] = (
        digest(
            runtime_manifest(
                Path(cfg["expert_registry"]), Path(cfg["full_phase_registry"]), Path(cfg["execution_policy"])
            )
        )
        == cfg["qualified_run_versions"][0]
    )
    counts = {
        t: c.execute(text("select count(*) from fao.grok_simulation_" + t)).scalar_one()
        for t in ["lot", "order", "fill", "ledger"]
    }
    o["counts"] = counts
    checks["zero_exposure_original_economics_counts"] = counts == {"lot": 0, "order": 2, "fill": 2, "ledger": 3}
    baseline = json.loads(Path("evidence/arch-007/2026-10-30/existing-account-economic-scope.json").read_text())
    checks["economics_unchanged"] = all(str(o["economics"][k]) == str(baseline[k]) for k in o["economics"])
    pairs = rows(
        "select w.*,t.source_snapshot from fao.arch_legacy_work_transfer t join fao.grok_operator_work w using(work_id) where t.disposition='PRESERVED_DELIVERY_PENDING'"
    )
    bad = []
    for r in pairs:
        for k, v in r["source_snapshot"].items():
            actual = r[k]
            if isinstance(actual, datetime) and v is not None:
                v = datetime.fromisoformat(v)
            elif k == "work_id":
                actual, v = str(actual), str(v)
            if actual != v:
                bad.append([str(r["work_id"]), k])
    o["legacy_original_work"] = {"records": len(pairs), "mismatches": bad}
    checks["preserved_original_work_fields_exact"] = len(pairs) >= 10 and not bad
    o["transfer"] = rows("select disposition,count(*) n from fao.arch_legacy_work_transfer group by disposition")
    checks["original1499transfers_preserved"] = (
        sum(x["n"] for x in o["transfer"]) >= 1499
        and next(x["n"] for x in o["transfer"] if x["disposition"] == "RESEARCH_REVOKED") == 1489
    )
    checks["legacy_research_disabled"] = not legacy_research_enabled(c)
    try:
        require_producer(c, EntityId.parse(cfg["account_id"]).value, cfg["strategy_ref"], None, route=LEGACY_PRODUCER)
        checks["old_route_rejected"] = False
    except ValueError as e:
        checks["old_route_rejected"] = True
        o["legacy_route_rejection"] = str(e)
    o["old_live_leases"] = rows(
        "select w.run_id,w.lease_owner,w.lease_expires_at from agent_checkpoint.v3_autonomy_workflow_run w join agent_shadow.expert_trace t using(run_id) where w.run_status='ACTIVE' and w.lease_expires_at>clock_timestamp() and t.task_key='arch007:producer-claim' and (t.content->'producer_claim'->>'generation')::int<10"
    )
    checks["no_old_live_leases"] = not o["old_live_leases"]
    o["natural_new_chains"] = []
    for w in rows(
        "select w.* from agent_checkpoint.v3_autonomy_workflow_run w where created_at>:started and trigger_origin in ('MARKET','SCHEDULE','ACCOUNT') and exists(select 1 from agent_shadow.expert_trace t where t.run_id=w.run_id and task_key='main_synthesize' and t.content->>'implementation_kind'='LLM_PROVIDER' and t.content->>'status'='COMPLETED') order by created_at desc limit 2",
        {"started": o["service"]["started_at"]},
    ):
        traces = rows("select task_key,content from agent_shadow.expert_trace where run_id=:id", {"id": w["run_id"]})
        s = c.execute(
            text("select content from agent_shadow.artifact where run_id=:id and kind='SNAPSHOT'"), {"id": w["run_id"]}
        ).scalar_one()
        proof = {"workflow": w, "snapshot": s, "provider": {}}
        for row in traces:
            t = row["content"]
            if row["task_key"] == "arch007:producer-claim":
                proof["producer_pin"] = t
            if t.get("implementation_kind") != "LLM_PROVIDER":
                continue
            p = ExpertProfile(**t["profile"]["config"])
            identity = p.payload()
            receipt = t["provider_receipt"]
            replay = invoke(p, t["input"], lambda request, receipt=receipt: receipt, profile_payload=identity)
            good = (
                t["status"] == "COMPLETED"
                and receipt["status"] == "completed"
                and identity == t["profile"]
                and digest(t["input"]) == t["input_sha256"]
                and replay["status"] == "COMPLETED"
                and replay.get("output") == t.get("output")
            )
            proof["provider"][p.role] = {
                "valid": good,
                "status": t["status"],
                "receipt_status": receipt["status"],
                "response_id": receipt["response_id"],
                "model": receipt["model"],
                "effort": receipt["reasoning_effort"],
                "input": t["input"],
                "output": t["output"],
            }
        o["natural_new_chains"].append(proof)
    checks["new_process_natural_Main_complete"] = any(
        {"main_select", "main_synthesize"} <= set(p["provider"]) and all(x["valid"] for x in p["provider"].values())
        for p in o["natural_new_chains"]
    )
    checks["new_Main_current_pin_JIT_owner_facts"] = any(
        p["producer_pin"]["producer_claim"]["config_version"] == cfg["config_version"]
        and p["producer_pin"]["producer_claim"]["generation"] >= 10
        and p["snapshot"]["owner_facts_status"] == "AVAILABLE"
        and p["snapshot"]["risk_facts"]["last_admission_evaluation"]["current_intent_health"] == "NOT_EVALUATED"
        and p["snapshot"]["risk_facts"]["last_admission_evaluation"]["evaluation_mode"] == "JIT_ON_COMPLETE_INTENT"
        and "health" not in p["snapshot"]["risk_facts"]
        and p["snapshot"]["risk_facts"]["last_admission_evaluation"]["stored_health_permit"]["permits"] is False
        and all(
            v["input"].get("snapshot", {}).get("risk_facts") == p["snapshot"]["risk_facts"]
            for v in p["provider"].values()
        )
        for p in o["natural_new_chains"]
    )
    o["latest_workflows"] = rows(
        "select run_id,trigger_origin,run_status,current_stage,last_error,created_at from agent_checkpoint.v3_autonomy_workflow_run order by created_at desc limit 5"
    )
o["static_ready"] = all(checks.values())
o["verdict"] = "STATIC_NEW_DEPLOYMENT_READY_PENDING_IMMEDIATE_FRESHNESS" if o["static_ready"] else "NOT_READY"
o["task_complete"] = False
(B / ("independent-current-" + str(o["producer"]["generation"]) + ".json")).write_text(
    json.dumps(o, indent=2, default=str) + "\n"
)
print(
    json.dumps(
        {
            "verdict": o["verdict"],
            "failed": [k for k, v in checks.items() if not v],
            "chains": [(str(p["workflow"]["run_id"]), list(p["provider"])) for p in o["natural_new_chains"]],
        },
        indent=2,
    )
)
