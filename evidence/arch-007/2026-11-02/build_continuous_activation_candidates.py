"""Evidence-only explicit existing-authority cutoff; no production mutations."""

import json
import shutil
import subprocess
import hashlib
from pathlib import Path
from datetime import UTC, datetime
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry

B = Path("evidence/arch-007/2026-11-02")
config = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
oldconfig = dict(config)
until = "2026-12-01T00:00:00+08:00"
paths = {}
checks = {}
for key, slug, script in [
    ("expert", "expert", "scripts/manage_arch_experts.py"),
    ("full_phase", "full-phase", "scripts/manage_arch_full_phase.py"),
]:
    src = Path(config[key + "_registry"])
    dst = B / (slug + "-profiles-continuous-candidate.json")
    shutil.copyfile(src, dst)
    cmd = [
        ".venv/bin/python",
        script,
        "activate",
        "--registry",
        str(dst),
        "--account-id",
        config["account_id"],
        "--decision-scope",
        config["decision_scope"],
        "--active-until",
        until,
        "--installed-runtime",
        ".runtime/arch007-installed-runtime.json",
        "--database-url",
        "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    ]
    if key == "full_phase":
        cmd += ["--strategy-ref", config["strategy_ref"]]
    r = subprocess.run(cmd, capture_output=True, text=True)
    (B / (slug + "-continuous-activation.log")).write_text(r.stdout + r.stderr)
    assert r.returncode == 0, r.stderr
    original = json.loads(src.read_text())
    candidate = json.loads(dst.read_text())
    assert original["profiles"] == candidate["profiles"]
    checks[key + "_profiles_and_receipts_unchanged"] = True
    for role in candidate["profiles"]:
        future = datetime.now(UTC) + __import__("datetime").timedelta(days=2)
        if key == "expert":
            ExpertRegistry(dst).resolve(
                role, {"account_id": config["account_id"], "decision_scope": config["decision_scope"]}, future
            )
        else:
            FullPhaseRegistry(dst).resolve(
                role,
                account_id=config["account_id"],
                decision_scope=config["decision_scope"],
                strategy_ref=config["strategy_ref"],
                now=future,
            )
        checks[key + ":" + role + "_resolve_after24h"] = True
    paths[key] = dst
bundle = runtime_versions(paths["expert"], paths["full_phase"], Path(config["execution_policy"]))
assert config["qualified_run_versions"] == [bundle]
basis = {
    "schema_version": "arch007-continuous-activation-config/1",
    "previous_config_version": config["config_version"],
    "account_id": config["account_id"],
    "decision_scope": config["decision_scope"],
    "strategy_ref": config["strategy_ref"],
    "mandate_id": config["mandate_id"],
    "binding_id": config["binding_id"],
    "qualified_run_versions": bundle,
    "expert_registry_sha256": digest(json.loads(paths["expert"].read_text())),
    "full_phase_registry_sha256": digest(json.loads(paths["full_phase"].read_text())),
    "calendar_sha256": config["calendar_sha256"],
    "execution_policy_sha256": digest(json.loads(Path(config["execution_policy"]).read_text())),
    "explicit_active_until": until,
}
(B / "continuous-config-version-material.json").write_text(json.dumps(basis, indent=2) + "\n")
version = digest(basis)
config["config_version"] = version
(B / "installed-runtime-continuous-candidate.json").write_text(json.dumps(config, indent=2) + "\n")
transition = json.loads((B / "producer-refresh-candidate.json").read_text())
assert transition["mandate_id"] == config["mandate_id"] and transition["binding_id"] == config["binding_id"]
transition.update(
    config_version=version,
    expected_generation=9,
    evidence_ref="evidence:arch007-20261102-continuous-activation",
    operation="TRANSITION_ONLY_REUSE_EXISTING_AUTHORITY",
)
(B / "producer-continuous-transition-candidate.json").write_text(json.dumps(transition, indent=2) + "\n")
files = [
    "expert-profiles-continuous-candidate.json",
    "full-phase-profiles-continuous-candidate.json",
    "installed-runtime-continuous-candidate.json",
    "continuous-config-version-material.json",
    "producer-continuous-transition-candidate.json",
]
report = {
    "status": "READY_FOR_INDEPENDENT_REVIEW_NOT_DEPLOYED",
    "implementation_model": "gpt-6.1-sol",
    "reasoning_effort": "medium",
    "production_writes": False,
    "provider_calls": 0,
    "checks": checks,
    "same_runtime_bundle": bundle,
    "new_config_version": version,
    "mandate_mode_ids_unchanged": True,
    "expected_generation": 9,
    "transition_only": "g9→g10PAUSED_NEW_OPEN then independentlyready g11ACTIVE, canonical resume; NO apply/NO new SQL authority",
    "candidate_files_sha256": {str(B / n): hashlib.sha256((B / n).read_bytes()).hexdigest() for n in files},
}
(B / "continuous-activation-candidate-verification.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report, indent=2))
