"""Validate new roles, activate evidence copies and read-only prepare authority."""

import json
import subprocess
import os
from pathlib import Path
from datetime import UTC, datetime
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry

B = Path("evidence/arch-007/2026-11-02")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
oldman = json.loads(Path(".runtime/arch007-qualified-manifest.json").read_text())
oldcandidate = json.loads(Path(".runtime/arch007-producer-candidate.json").read_text())
registries = {}
checks = {}
for k, slug, script in [
    ("expert", "expert", "scripts/manage_arch_experts.py"),
    ("full_phase", "full-phase", "scripts/manage_arch_full_phase.py"),
]:
    p = B / (slug + "-profiles-current-runner.json")
    r = json.loads(p.read_text())
    old = json.loads(Path(cfg[k + "_registry"]).read_text())
    assert set(r["profiles"]) == set(old["profiles"])
    for role, e in r["profiles"].items():
        assert e["qualification"]["status"] == "COMPLETED" and e["config"] == old["profiles"][role]["config"], role
    cmd = [
        ".venv/bin/python",
        script,
        "activate",
        "--registry",
        str(p),
        "--account-id",
        cfg["account_id"],
        "--decision-scope",
        cfg["decision_scope"],
        "--active-minutes",
        "1440",
    ]
    if k == "full_phase":
        cmd += ["--strategy-ref", cfg["strategy_ref"]]
    res = subprocess.run(cmd, capture_output=True, text=True)
    (B / (slug + "-current-activation.log")).write_text(res.stdout + res.stderr)
    assert res.returncode == 0, res.stderr
    r = json.loads(p.read_text())
    registries[k] = r
    for role in r["profiles"]:
        if k == "expert":
            ExpertRegistry(p).resolve(
                role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, datetime.now(UTC)
            )
        else:
            FullPhaseRegistry(p).resolve(
                role,
                account_id=cfg["account_id"],
                decision_scope=cfg["decision_scope"],
                strategy_ref=cfg["strategy_ref"],
                now=datetime.now(UTC),
            )
        checks[k + ":" + role] = "EXACT_IDENTITY_AND_PROVIDER_RECEIPT_VALID"
manifest = {
    **oldman,
    "profiles": {
        "research": {r: e["qualification"]["profile_sha256"] for r, e in registries["expert"]["profiles"].items()},
        "full_plan": {r: e["qualification"]["profile_sha256"] for r, e in registries["full_phase"]["profiles"].items()},
    },
    "full_phase_versions_hash": registries["full_phase"]["activation"]["profiles_sha256"],
}
(B / "qualified-manifest-current.json").write_text(json.dumps(manifest, indent=2) + "\n")
rv = digest(manifest)
# Explicit version material binds the reviewed current model identities, scoped activation and unchanged execution/calendar; new mandate/binding IDs are output from prepare.
basis = {
    "schema_version": "arch007-refresh-config-version/1",
    "previous_config_version": cfg["config_version"],
    "account_id": cfg["account_id"],
    "decision_scope": cfg["decision_scope"],
    "strategy_ref": cfg["strategy_ref"],
    "qualified_run_versions": rv,
    "expert_registry_sha256": digest(registries["expert"]),
    "full_phase_registry_sha256": digest(registries["full_phase"]),
    "execution_policy_sha256": manifest["execution_policy_sha256"],
    "calendar_sha256": cfg["calendar_sha256"],
    "expires_at": oldcandidate["expires_at"],
}
(B / "refresh-config-version-material.json").write_text(json.dumps(basis, indent=2) + "\n")
cv = digest(basis)
cmd = [
    ".venv/bin/python",
    "scripts/manage_arch_producer.py",
    "prepare",
    "--database-url",
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    "--candidate",
    str(B / "producer-refresh-candidate.json"),
    "--scope",
    cfg["decision_scope"],
    "--session",
    "DAY",
    "--session",
    "NIGHT",
    "--expires-at",
    oldcandidate["expires_at"],
    "--run-versions",
    rv,
    "--qualified-ref",
    "qualified:arch007-current-runner-20261102-14-role-manifest",
    "--config-version",
    cv,
    "--evidence-ref",
    "evidence:arch007-20261102-role-refresh",
    "--expected-generation",
    "7",
]
env = dict(os.environ, PGOPTIONS="-c default_transaction_read_only=on")
res = subprocess.run(cmd, capture_output=True, text=True, env=env)
(B / "producer-refresh-prepare.log").write_text(res.stdout + res.stderr)
assert res.returncode == 0, res.stderr
v = json.loads((B / "producer-refresh-candidate.json").read_text())
newcfg = {
    **cfg,
    "mandate_id": v["mandate_id"],
    "binding_id": v["binding_id"],
    "qualified_run_versions": [rv],
    "config_version": cv,
}
(B / "installed-runtime-current-candidate.json").write_text(json.dumps(newcfg, indent=2) + "\n")
report = {
    "status": "CANDIDATE_ONLY_REQUIRES_INDEPENDENT_REVIEW_AND_ROOT_GUARDED_APPLY",
    "model": "gpt-6.1-sol",
    "reasoning_effort": "medium",
    "checks": checks,
    "run_versions_sha256": rv,
    "config_version": cv,
    "old_economic_scope_preserved": all(
        v[k] == oldcandidate[k]
        for k in [
            "scope",
            "scope_sha256",
            "risk_ref",
            "risk_sha256",
            "risk_ceiling",
            "expires_at",
            "account_config_sha256",
        ]
    ),
    "expected_generation": v["expected_generation"],
    "apply_initial_state": "PAUSED_NEW_OPEN",
    "production_mutations": False,
}
assert report["old_economic_scope_preserved"]
(B / "refresh-candidate-verification.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report, indent=2))
