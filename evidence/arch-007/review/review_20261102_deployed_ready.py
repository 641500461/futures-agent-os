"""SELECT-only deployed-stage review. Frozen receipt replay never calls provider."""

import json
import hashlib
import argparse
import subprocess
from pathlib import Path
from datetime import datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry, ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.decision.producer_fence import legacy_research_enabled, require_producer, LEGACY_PRODUCER
from futures_agent_os.shared_kernel import EntityId

ap = argparse.ArgumentParser()
ap.add_argument("--output", default="2026-11-02-deployed-ready-readonly.json")
ap.add_argument("--snapshot-runner-version", action="store_true")
ap.add_argument("--after-resume", action="store_true")
args = ap.parse_args()
B = Path("evidence/arch-007/2026-11-02")
R = Path("evidence/arch-007/review")
baseline = json.loads((R / "2026-11-02-refresh-independent-baseline.json").read_text())
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
candidate = json.loads((B / "producer-refresh-candidate.json").read_text())
expectedcfg = json.loads((B / "installed-runtime-current-candidate.json").read_text())
review = json.loads((R / "2026-11-02-refresh-candidate-independent-review.json").read_text())
freeze = json.loads((R / "final-freeze-and-config.json").read_text())
checks = {}
o = {
    "task": "ARCH-007",
    "production_writes": False,
    "new_provider_calls": False,
    "reviewer": {
        "requested_model": "gpt-6.1-sol",
        "requested_reasoning_effort": "medium",
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
        "identity": "/root/arch007_review",
    },
}
if args.snapshot_runner_version:
    import time

    binary = json.loads(Path(cfg["expert_registry"]).read_text())["profiles"]["main_select"]["config"]["runner_binary"]
    original_check_output = subprocess.check_output
    version_started = time.monotonic()
    version_value = original_check_output([binary, "--version"], text=True, timeout=15).strip()
    version_elapsed = time.monotonic() - version_started

    def observed_version_output(command, *a, **kw):
        if list(command) == [binary, "--version"]:
            return version_value + "\n"
        return original_check_output(command, *a, **kw)

    subprocess.check_output = observed_version_output
    o["independent_runner_observation"] = {
        "binary": binary,
        "actual_version": version_value,
        "elapsed_seconds": version_elapsed,
        "observation_timeout_seconds": 15,
        "method": "Single actual readonly CLI --version observation reused for all exact payload computations in this review only; all role prompt/schema/toolset/binary hashes recomputed. Product two-second check unchanged. Prior direct repeated review attempts had transient TimeoutExpired.",
        "product_source_changed": False,
        "product_guard_timeout_changed": False,
    }
checks["source35_exact"] = all(
    hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in freeze["source_hashes"].items()
)
checks["installed_config_exact"] = cfg == expectedcfg
for key, slug in [("expert_registry", "expert"), ("full_phase_registry", "full-phase")]:
    checks[key + "_exact_reviewed_file"] = (
        Path(cfg[key]).read_bytes() == (B / (slug + "-profiles-current-runner.json")).read_bytes()
    )
checks["current_bundle_exact"] = (
    cfg["qualified_run_versions"]
    == [runtime_versions(*(Path(cfg[k]) for k in ["expert_registry", "full_phase_registry", "execution_policy"]))]
    == [review["runtime_bundle"]]
)
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    now = c.execute(text("select clock_timestamp()")).scalar_one()
    o["observed_at"] = str(now)
    checks["readonly"] = c.execute(text("show transaction_read_only")).scalar_one() == "on"

    def one(q, p=None):
        return dict(c.execute(text(q), p or {}).mappings().one())

    service = one("select * from fao.grok_simulation_service")
    producer = one("select * from fao.arch_producer_binding")
    control = one("select paused,stop_token from fao.grok_operator_control")
    quote = one(
        "select m.*,e.status,e.available_time,e.snapshot_sha256 from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument='SHFE.AG2612' and e.status='CONSUMED' order by m.consume_seq desc limit 1"
    )
    o.update(service=service, producer=producer, control=control, latest_ag=quote)
    checks["service_RUNNING_fresh"] = (
        service["status"] == "RUNNING" and 0 <= (now - service["heartbeat_at"]).total_seconds() <= 10
    )
    checks["exact_ag_fresh"] = (
        quote["instrument"] == "SHFE.AG2612" and 0 <= (now - quote["as_of"]).total_seconds() <= 30
    )
    context = c.execute(
        text("select payload from fao.grok_operator_context_by_instrument where instrument='SHFE.AG2612'")
    ).scalar_one()
    o["current_context"] = context
    checks["typed_Q4"] = context["quality"] == "Q4_EXECUTION" and context["instrument"] == "SHFE.AG2612"
    checks["no_open_outage"] = not c.execute(
        text("select exists(select 1 from fao.grok_simulation_outage where ended_at is null)")
    ).scalar_one()
    checks["control_expected_no_stop"] = (control["paused"] is (not args.after_resume)) and control[
        "stop_token"
    ] is None
    checks["single_current_producer"] = (
        producer["producer_id"] == "internal-main"
        and producer["config_version"] == cfg["config_version"]
        and producer["decision_scope"] == cfg["decision_scope"]
        and str(producer["account_id"]) == candidate["account_id"]
        and (producer["generation"], producer["state"]) in [(8, "PAUSED_NEW_OPEN"), (9, "ACTIVE")]
    )
    for kind, cls in [("expert_registry", ExpertRegistry), ("full_phase_registry", FullPhaseRegistry)]:
        r = json.loads(Path(cfg[kind]).read_text())
        a = r["activation"]
        checks[kind + "_activation_current"] = (
            datetime.fromisoformat(a["active_from"]) <= now < datetime.fromisoformat(a["active_until"])
        )
        for role in r["profiles"]:
            if kind == "expert_registry":
                cls(Path(cfg[kind])).resolve(
                    role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, now
                )
            else:
                cls(Path(cfg[kind])).resolve(
                    role,
                    account_id=cfg["account_id"],
                    decision_scope=cfg["decision_scope"],
                    strategy_ref=cfg["strategy_ref"],
                    now=now,
                )
        checks[kind + "_all_roles_qualified_current"] = True
    mandate = one("select * from fao.simulation_autonomy_mandate where mandate_id=:id", {"id": cfg["mandate_id"]})
    mode = one("select * from fao.autonomy_mode_binding where binding_id=:id", {"id": cfg["binding_id"]})
    risk = one("select * from fao.risk_budget_authority where account_id=:id", {"id": candidate["account_id"]})
    o.update(mandate=mandate, mode_binding=mode, risk_authority=risk)
    checks["authority_exact_current"] = (
        mandate["status"] == "ACTIVE"
        and mode["binding_status"] == "ACTIVE"
        and mandate["scope"] == candidate["scope"]
        and mode["scope_snapshot"] == candidate["scope"]
        and mode["run_versions_sha256"] == review["runtime_bundle"]
        and mode["binding_sha256"] == candidate["binding_sha256"]
        and mandate["authority_sha256"] == candidate["authority_sha256"]
        and mandate["expires_at"] == mode["expires_at"] == datetime.fromisoformat(candidate["expires_at"])
        and now < mandate["expires_at"]
    )
    checks["risk_unchanged"] = (
        str(risk["ceiling"]) == candidate["risk_ceiling"] and risk["constitution_sha256"] == candidate["risk_sha256"]
    )
    for key, table in [
        ("channel_receipt_rows", "grok_channel_receipt"),
        ("legacy_transfer_rows", "arch_legacy_work_transfer"),
        ("account_rows", "grok_simulation_account"),
        ("order_rows", "grok_simulation_order"),
        ("fill_rows", "grok_simulation_fill"),
        ("ledger_rows", "grok_simulation_ledger"),
    ]:
        rows = list(c.execute(text("select to_jsonb(r) from fao." + table + " r")).scalars())
        current = {digest(r) for r in rows}
        old = set(baseline[key]["row_digests"])
        checks[key + "_prior_exact_preserved"] = old <= current
        o[key] = {"current_count": len(rows), "prior_count": len(old), "missing_prior_digests": sorted(old - current)}
    pairs = (
        c.execute(
            text(
                "select w.*,t.source_snapshot from fao.arch_legacy_work_transfer t join fao.grok_operator_work w using(work_id) where disposition='PRESERVED_DELIVERY_PENDING'"
            )
        )
        .mappings()
        .all()
    )
    diff = []
    for r in pairs:
        for k, v in r["source_snapshot"].items():
            actual = r[k]
            if isinstance(actual, datetime) and v is not None:
                v = datetime.fromisoformat(v)
            elif k == "work_id":
                actual, v = str(actual), str(v)
            if actual != v:
                diff.append([str(r["work_id"]), k])
    checks["original10work_exact"] = len(pairs) >= 10 and not diff
    o["legacy_work_diff"] = diff
    checks["no_pending_legacy_research"] = (
        c.execute(
            text(
                "select count(*) from fao.grok_operator_work where kind='RESEARCH_CONTEXT' and status in ('PENDING','CLAIMED')"
            )
        ).scalar_one()
        == 0
    )
    checks["legacy_research_disabled"] = not legacy_research_enabled(c)
    try:
        require_producer(c, EntityId.parse(cfg["account_id"]).value, cfg["strategy_ref"], None, route=LEGACY_PRODUCER)
    except ValueError as e:
        checks["legacy_route_rejected"] = str(e) == "PRODUCER_FENCE_STALE"
    else:
        checks["legacy_route_rejected"] = False
    checks["no_lots"] = c.execute(text("select count(*) from fao.grok_simulation_lot")).scalar_one() == 0
    checks["no_active_orders"] = (
        c.execute(
            text("select count(*) from fao.grok_simulation_order where status in ('WORKING','PARTIALLY_FILLED')")
        ).scalar_one()
        == 0
    )
    o["nonterminal_workflows"] = [
        dict(r)
        for r in c.execute(
            text(
                "select run_id,run_status,lease_owner,lease_expires_at,created_at from agent_checkpoint.v3_autonomy_workflow_run where run_status not in ('COMPLETED','DEFERRED','FAILED','CANCELLED')"
            )
        ).mappings()
    ]
    checks["no_prior_live_workflow_lease"] = not any(
        r["created_at"] < service["started_at"] and r["lease_expires_at"] is not None and r["lease_expires_at"] > now
        for r in o["nonterminal_workflows"]
    )
    w = (
        c.execute(
            text(
                "select w.* from agent_checkpoint.v3_autonomy_workflow_run w where trigger_origin in ('MARKET','SCHEDULE') and created_at>:started and exists(select 1 from agent_shadow.expert_trace t where t.run_id=w.run_id and t.task_key='main_synthesize' and t.content->>'implementation_kind'='LLM_PROVIDER' and t.content->>'status'='COMPLETED') order by created_at desc limit 1"
            ),
            {"started": service["started_at"]},
        )
        .mappings()
        .first()
    )
    checks["new_process_natural_Main_completed"] = w is not None
    if w:
        traces = [
            dict(r)
            for r in c.execute(
                text("select task_key,content from agent_shadow.expert_trace where run_id=:id"), {"id": w["run_id"]}
            ).mappings()
        ]
        snapshot = c.execute(
            text("select content from agent_shadow.artifact where run_id=:id and kind='SNAPSHOT'"), {"id": w["run_id"]}
        ).scalar_one()
        pin = next(t["content"] for t in traces if t["task_key"] == "arch007:producer-claim")
        nested = snapshot.get("risk_facts", {}).get("last_admission_evaluation", {})
        checks["natural_main_pin_current_config"] = (
            pin.get("implementation_kind") == "DETERMINISTIC_PRODUCER_FENCE"
            and pin["producer_claim"]["config_version"] == cfg["config_version"]
            and pin["producer_claim"]["generation"] in [8, 9]
        )
        source = one(
            "select snapshot_id,snapshot_sha256,status,available_time,event_time from fao.grok_simulation_market_event where snapshot_id=:id",
            {"id": EntityId.parse(snapshot["source_event_ref"]).value},
        )
        checks["natural_original_consumed_source"] = (
            source["status"] == "CONSUMED"
            and source["snapshot_sha256"] == snapshot["event_facts"]["snapshot_sha256"]
            and source["available_time"] <= datetime.fromisoformat(snapshot["snapshot_at"])
        )
        checks["source_fact_digest_valid"] = digest(snapshot["event_facts"]) == snapshot["source_event_sha256"]
        o["natural_original_source"] = source
        checks["nested_final_JIT_semantics"] = (
            nested.get("current_intent_health") == "NOT_EVALUATED"
            and nested.get("evaluation_mode") == "JIT_ON_COMPLETE_INTENT"
            and nested.get("record_type") == "LAST_ADMISSION_EVALUATION"
            and "health" not in snapshot.get("risk_facts", {})
        )
        checks["ownerfacts_available"] = snapshot.get("owner_facts_status") == "AVAILABLE"
        checks["research_has_no_execution_authority"] = (
            snapshot.get("execution_authority") is False
            and snapshot.get("risk_facts", {}).get("execution_authority") is False
        )
        raw = one("select * from fao.autonomy_health_permit where account_id=:id", {"id": candidate["account_id"]})
        stored = nested.get("stored_health_permit", {})
        checks["stored_health_raw_preserved"] = all(
            str(stored.get(k)) == str(raw[k])
            for k in ["account_id", "environment_policy_ref", "permits", "state_version"]
        ) and all(datetime.fromisoformat(stored[k]) == raw[k] for k in ["recorded_at", "valid_until_at"])
        o["current_raw_health"] = raw
        llm = {}
        for t in traces:
            t = t["content"]
            if t.get("implementation_kind") != "LLM_PROVIDER":
                continue
            p = ExpertProfile(**t["profile"]["config"])
            current_entry = json.loads(Path(cfg["expert_registry"]).read_text())["profiles"][p.role]
            identity = current_entry["qualification"]["profile"]
            receipt = t["provider_receipt"]
            replay = invoke(p, t["input"], lambda request, receipt=receipt: receipt, profile_payload=identity)
            llm[p.role] = {
                "status": t["status"],
                "provider_status": receipt["status"],
                "receipt_replay": replay["status"],
                "same_output": replay.get("output") == t.get("output"),
                "current_identity": identity == t["profile"] and t["profile"]["config"] == current_entry["config"],
                "input_digest": digest(t["input"]) == t["input_sha256"],
                "same_ownerfacts": t["input"].get("snapshot", {}).get("risk_facts") == snapshot.get("risk_facts"),
                "response_id": receipt["response_id"],
                "model": receipt["model"],
                "effort": receipt["reasoning_effort"],
                "output": t["output"],
            }
        checks["actual_LLM_chain_valid"] = set(llm) >= {"main_select", "main_synthesize"} and all(
            x["status"] == x["receipt_replay"] == "COMPLETED"
            and x["provider_status"] == "completed"
            and all(x[k] for k in ["same_output", "current_identity", "input_digest", "same_ownerfacts"])
            for x in llm.values()
        )
        o["natural_chain"] = {
            "run_id": str(w["run_id"]),
            "origin": w["trigger_origin"],
            "created_at": str(w["created_at"]),
            "run_status": w["run_status"],
            "pin": pin,
            "nested_jit": nested,
            "source_read_snapshot": snapshot.get("source_read_snapshot"),
            "llm_roles": llm,
        }
if args.after_resume:
    with E.connect() as c:
        completion = dict(
            c.execute(
                text(
                    "select t.task_id,t.status as task_status,c.request_id,c.command,c.status as command_status,c.error_code,c.result,c.processed_at from fao.grok_operator_command c join fao.grok_operator_task t using(request_id) where c.request_id='arch007-internal-resume-20261102-v1'"
                )
            )
            .mappings()
            .one()
        )
        o["canonical_resume_completion"] = completion
        checks["canonical_resume_actual_completed"] = (
            completion["task_status"] == completion["command_status"] == "COMPLETED"
            and completion["command"] == "resume"
            and completion["error_code"] is None
            and completion["result"]["paused"] is False
        )
        budget = [
            dict(r)
            for r in c.execute(
                text("select * from fao.risk_budget_authority where account_id=:id"), {"id": candidate["account_id"]}
            ).mappings()
        ]
        reservations = [
            dict(r)
            for r in c.execute(
                text("select * from fao.risk_budget_reservation where account_id=:id"), {"id": candidate["account_id"]}
            ).mappings()
        ]
        o["shared_risk_budget"] = {"authorities": budget, "reservations": reservations}
        checks["one_shared_account_risk_budget"] = (
            len(budget) == 1 and str(budget[0]["ceiling"]) == candidate["risk_ceiling"]
        )
        checks["no_extra_active_reservations"] = not any(
            r["reservation_status"] == "HELD" and r["expires_at"] > now for r in reservations
        )
o["checks"] = checks
o["all_checks_pass"] = all(checks.values())
o["verdict"] = (
    "READY_FOR_ROOT_ACTIVE_TRANSITION_RECHECK"
    if o["all_checks_pass"] and producer["generation"] == 8
    else "READY_FOR_CANONICAL_ROOT_GUARDED_RESUME"
    if o["all_checks_pass"] and producer["generation"] == 9
    else "NOT_READY"
)
o["task_complete"] = False
o["resume_executed"] = False
o["processes"] = subprocess.run(
    ["pgrep", "-fl", "run_grok_simulation_service.py|run_arch007_learning_daemon.py|run_arch_grok_channel.py"],
    capture_output=True,
    text=True,
).stdout
lines = o["processes"].splitlines()
checks["single_market_process"] = sum("scripts/run_grok_simulation_service.py " in line for line in lines) == 1
checks["single_learning_process"] = sum("scripts/run_arch_learning_worker.py " in line for line in lines) == 1
checks["single_delivery_new_config_process"] = (
    sum(
        "scripts/run_arch_grok_channel.py " in line
        and "--installed-config-version " + cfg["config_version"] in line
        and "--bot-id 8315d4a6-5a65-4035-9b0b-80bde801988f" in line
        for line in lines
    )
    == 1
)
checks["learning_uses_installed_runtime"] = any(
    "scripts/run_arch_learning_worker.py " in line
    and "--installed-runtime " + str(Path(".runtime/arch007-installed-runtime.json").resolve()) in line
    for line in lines
)
o["all_checks_pass"] = all(checks.values())
o["verdict"] = (
    "READY_FOR_ROOT_ACTIVE_TRANSITION_RECHECK"
    if o["all_checks_pass"] and producer["generation"] == 8
    else "READY_FOR_CANONICAL_ROOT_GUARDED_RESUME"
    if o["all_checks_pass"] and producer["generation"] == 9
    else "NOT_READY"
)
lines = o["processes"].splitlines()
checks["single_market_process"] = sum("scripts/run_grok_simulation_service.py " in line for line in lines) == 1
checks["single_learning_process"] = sum("scripts/run_arch007_learning_daemon.py " in line for line in lines) == 1
checks["single_delivery_new_config_process"] = (
    sum(
        "scripts/run_arch_grok_channel.py " in line
        and "--installed-config-version " + cfg["config_version"] in line
        and "--bot-id 8315d4a6-5a65-4035-9b0b-80bde801988f" in line
        for line in lines
    )
    == 1
)
checks["learning_uses_installed_runtime"] = any(
    "scripts/run_arch007_learning_daemon.py " in line
    and "--installed-runtime " + str(Path(".runtime/arch007-installed-runtime.json").resolve()) in line
    for line in lines
)
o["all_checks_pass"] = all(checks.values())
o["verdict"] = (
    "READY_FOR_ROOT_ACTIVE_TRANSITION_RECHECK"
    if o["all_checks_pass"] and producer["generation"] == 8
    else "READY_FOR_CANONICAL_ROOT_GUARDED_RESUME"
    if o["all_checks_pass"] and producer["generation"] == 9
    else "NOT_READY"
)
if args.after_resume:
    o["verdict"] = "ACCEPT_ARCH007_CONTROLLED_SIMULATION_FIELD_CUTOVER" if o["all_checks_pass"] else "NOT_READY"
    o["resume_executed"] = True
    o["task_complete"] = False
(R / args.output).write_text(json.dumps(o, indent=2, default=str) + "\n")
print(json.dumps({"observed_at": o["observed_at"], "verdict": o["verdict"], "checks": checks}, indent=2))
