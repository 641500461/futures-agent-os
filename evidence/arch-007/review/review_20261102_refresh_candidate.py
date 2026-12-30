"""Independent candidate verification; production SELECT only, no live provider calls."""

import json
import hashlib
from pathlib import Path
from datetime import UTC, datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry, ExpertProfile
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry, FullPhaseProfile
from futures_agent_os.agent_orchestration.runtime_versions import runtime_manifest

B = Path("evidence/arch-007/2026-11-02")
R = Path("evidence/arch-007/review")
old = json.loads((R / "2026-11-02-refresh-independent-baseline.json").read_text())
freeze = json.loads((R / "final-freeze-and-config.json").read_text())
cfg = json.loads((B / "installed-runtime-current-candidate.json").read_text())
v = json.loads((B / "producer-refresh-candidate.json").read_text())
orig = json.loads(Path(".runtime/arch007-producer-candidate.json").read_text())
material = json.loads((B / "refresh-config-version-material.json").read_text())
checks = {}
roles = {}
now = datetime.now(UTC)
for kind, slug, cls, regcls in [
    ("expert_registry", "expert", ExpertProfile, ExpertRegistry),
    ("full_phase_registry", "full-phase", FullPhaseProfile, FullPhaseRegistry),
]:
    p = B / (slug + "-profiles-current-runner.json")
    r = json.loads(p.read_text())
    prior = old["registries"][kind]
    checks[kind + "_same_roles"] = set(r["profiles"]) == set(prior["profiles"])
    act = r["activation"]
    checks[kind + "_same_activation_scope"] = all(
        act[k] == prior["activation"][k]
        for k in ["account_id", "decision_scope", "mode", "profiles_sha256"]
        if k != "profiles_sha256"
    ) and (kind != "full_phase_registry" or act["strategy_ref"] == cfg["strategy_ref"])
    checks[kind + "_activation_current_le1440"] = (
        datetime.fromisoformat(act["active_from"]) <= now < datetime.fromisoformat(act["active_until"])
        and 0
        < (datetime.fromisoformat(act["active_until"]) - datetime.fromisoformat(act["active_from"])).total_seconds()
        <= 86400
    )
    for role, e in r["profiles"].items():
        prior_e = prior["profiles"][role]
        profile = cls(**e["config"])
        payload = profile.payload()
        q = e["qualification"]
        diff = {
            key: {"old": prior_e["qualification"]["profile"].get(key), "new": payload.get(key)}
            for key in set(payload) | set(prior_e["qualification"]["profile"])
            if payload.get(key) != prior_e["qualification"]["profile"].get(key)
        }
        if kind == "expert_registry":
            regcls(p).resolve(role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, now)
        else:
            regcls(p).resolve(
                role,
                account_id=cfg["account_id"],
                decision_scope=cfg["decision_scope"],
                strategy_ref=cfg["strategy_ref"],
                now=now,
            )
        key = kind + ":" + role
        checks[key] = (
            e["config"] == prior_e["config"]
            and q["input"] == prior_e["qualification"]["input"]
            and q["status"] == "COMPLETED"
            and q["profile"] == payload
            and q["profile_sha256"] == digest(payload)
            and set(diff) == {"runner_version"}
            and q["provider_receipt"]["model"] == "gpt-6.1-sol"
            and q["provider_receipt"]["reasoning_effort"] == "low"
        )
        roles[key] = {
            "exact_provider_receipt_revalidated": True,
            "config_unchanged": e["config"] == prior_e["config"],
            "frozen_input_unchanged": q["input"] == prior_e["qualification"]["input"],
            "payload_diff": diff,
            "response_id": q["provider_receipt"]["response_id"],
            "provider_status": q["provider_receipt"]["status"],
            "usage": q["provider_receipt"]["usage"],
        }
manifest = runtime_manifest(
    B / "expert-profiles-current-runner.json",
    B / "full-phase-profiles-current-runner.json",
    Path(cfg["execution_policy"]),
)
rv = digest(manifest)
checks["manifest_exact"] = manifest == json.loads((B / "qualified-manifest-current.json").read_text())
checks["bundle_exact"] = cfg["qualified_run_versions"] == [rv] and v["run_versions_sha256"] == rv
checks["configversion_exact_new"] = (
    cfg["config_version"] == v["config_version"] == digest(material)
    and cfg["config_version"] != old["config"]["config_version"]
)
checks["runtime_changes_only_reviewed_keys"] = all(
    cfg[k] == old["config"][k]
    for k in old["config"]
    if k not in ["mandate_id", "binding_id", "qualified_run_versions", "config_version"]
) and set(cfg) == set(old["config"])
checks["new_authority_ids"] = (
    cfg["mandate_id"] == v["mandate_id"] != old["config"]["mandate_id"]
    and cfg["binding_id"] == v["binding_id"] != old["config"]["binding_id"]
)
checks["same_economic_scope_and_cutoff"] = all(
    v[k] == orig[k]
    for k in [
        "account_id",
        "decision_scope",
        "strategy_ref",
        "account_config_sha256",
        "scope",
        "scope_sha256",
        "risk_ref",
        "risk_sha256",
        "risk_ceiling",
        "expires_at",
    ]
)
checks["expected_g7_and_simonly"] = (
    v["expected_generation"] == 7 and v["health_permits"] is False and v["real_routing_enabled"] is False
)
checks["calendar_exact"] = hashlib.sha256(Path(cfg["calendar_file"]).read_bytes()).hexdigest() == cfg["calendar_sha256"]
checks["source35_exact"] = all(
    hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in freeze["source_hashes"].items()
)
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    observed = c.execute(text("select clock_timestamp()")).scalar_one()
    producer = dict(c.execute(text("select * from fao.arch_producer_binding")).mappings().one())
    control = dict(c.execute(text("select paused,stop_token from fao.grok_operator_control")).mappings().one())
    counts = {
        t: c.execute(text("select count(*) from fao.grok_simulation_" + t)).scalar_one()
        for t in ["lot", "order", "fill", "ledger"]
    }
    checks["production_g7paused_unmodified"] = (
        producer["generation"] == 7
        and producer["config_version"] == old["config"]["config_version"]
        and control["paused"]
        and control["stop_token"] is None
    )
    checks["no_exposure"] = counts == {"lot": 0, "order": 2, "fill": 2, "ledger": 3}
    checks["readonly"] = c.execute(text("show transaction_read_only")).scalar_one() == "on"
files = [
    B / "expert-profiles-current-runner.json",
    B / "full-phase-profiles-current-runner.json",
    B / "qualified-manifest-current.json",
    B / "refresh-config-version-material.json",
    B / "producer-refresh-candidate.json",
    B / "installed-runtime-current-candidate.json",
]
out = {
    "task": "ARCH-007",
    "observed_at": str(observed),
    "reviewer": {
        "requested_model": "gpt-6.1-sol",
        "requested_reasoning_effort": "medium",
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
        "identity": "/root/arch007_review",
    },
    "verdict": "ACCEPT_CANDIDATE_FOR_ROOT_GUARDED_PAUSED_APPLY" if all(checks.values()) else "REJECT_CANDIDATE",
    "checks": checks,
    "roles": roles,
    "candidate_file_hashes": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
    "runtime_bundle": rv,
    "producer": producer,
    "control": control,
    "counts": counts,
    "production_writes": False,
    "provider_calls": False,
    "resume_permission": False,
    "task_complete": False,
    "root_sequence": "guarded stop and unloaded; backup exact prior config/registries; install candidate registry/config and official apply g7=>g8 PAUSED_NEW_OPEN; guarded start; restart learning/delivery matching new config; new natural current Main/readbacks; independently ready before g9 ACTIVE/canonical guarded resume",
}
(R / "2026-11-02-refresh-candidate-independent-review.json").write_text(json.dumps(out, indent=2, default=str) + "\n")
print(json.dumps({"verdict": out["verdict"], "checks": checks, "runtime_bundle": rv}, indent=2))
assert all(checks.values())
