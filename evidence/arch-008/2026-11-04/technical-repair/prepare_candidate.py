"""Prepare the technical-repair installation candidate. PostgreSQL is forced READ ONLY."""

from datetime import UTC, datetime
import hashlib
import json
import re
import os
from pathlib import Path
import subprocess

from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke as expert_invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, invoke as full_invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_manifest

BASE = Path(".runtime/arch008-repair")
PUBLIC = Path("evidence/arch-008/2026-11-04/technical-repair")
config = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
old = json.loads(Path(".runtime/arch007-producer-candidate.json").read_text())
paths = [BASE / "expert-profiles.json", BASE / "full-phase-profiles.json"]
checks = {}
for path, profile_type, invoke in zip(paths, [ExpertProfile, FullPhaseProfile], [expert_invoke, full_invoke]):
    registry = json.loads(path.read_text())
    assert "activation" not in registry
    for role, entry in registry["profiles"].items():
        q = entry["qualification"]
        assert q["status"] == "COMPLETED" and q["input_sha256"] == digest(q["input"])
        assert entry["config"]["revision"] == 2
        replay = invoke(profile_type(**entry["config"]), q["input"], lambda request, q=q: q["provider_receipt"])
        assert replay["status"] == "COMPLETED" and replay["output"] == q["output"]
        assert replay["profile_sha256"] == q["profile_sha256"]
        checks[path.name + ":" + role] = "EXACT_CURRENT_IDENTITY_AND_REAL_RECEIPT_REPLAY_PASS"
manifest = runtime_manifest(*paths, Path(config["execution_policy"]))
bundle = digest(manifest)
(BASE / "qualified-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
source_files = [
    "src/futures_agent_os/agent_orchestration/" + x
    for x in ["arch_experts.py", "arch_full_phase.py", "runner_identity.py"]
]
basis = {
    "schema_version": "arch008-technical-repair-config/1",
    "previous_config_version": config["config_version"],
    "account_id": config["account_id"],
    "decision_scope": config["decision_scope"],
    "strategy_ref": config["strategy_ref"],
    "qualified_run_versions": bundle,
    "qualifications_only_sha256": [digest(json.loads(path.read_text())["profiles"]) for path in paths],
    "execution_policy_sha256": manifest["execution_policy_sha256"],
    "calendar_sha256": config["calendar_sha256"],
    "expires_at": old["expires_at"],
    "source_sha256": {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in source_files},
}
version = digest(basis)
(BASE / "config-version-material.json").write_text(json.dumps(basis, indent=2) + "\n")
command = [
    ".venv/bin/python",
    "scripts/manage_arch_producer.py",
    "prepare",
    "--database-url",
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    "--candidate",
    str(BASE / "producer-candidate.json"),
    "--scope",
    config["decision_scope"],
    "--session",
    "DAY",
    "--session",
    "NIGHT",
    "--expires-at",
    "2026-12-01T00:00:00+08:00",
    "--run-versions",
    bundle,
    "--qualified-ref",
    "qualified:arch008-20261104-pinned-runner-14-roles",
    "--config-version",
    version,
    "--evidence-ref",
    "evidence:arch008-20261104-technical-repair",
    "--expected-generation",
    "11",
]
proc = subprocess.run(
    command,
    env={**os.environ, "PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=30000"},
    capture_output=True,
    text=True,
)
(BASE / "producer-prepare.log").write_text(proc.stdout + proc.stderr)
assert proc.returncode == 0
candidate = json.loads((BASE / "producer-candidate.json").read_text())
preserved = {
    key: candidate[key] == old[key]
    for key in [
        "scope",
        "scope_sha256",
        "risk_ref",
        "risk_sha256",
        "risk_ceiling",
        "expires_at",
        "account_config_sha256",
    ]
}
assert all(preserved.values())
new_config = {
    **config,
    "mandate_id": candidate["mandate_id"],
    "binding_id": candidate["binding_id"],
    "qualified_run_versions": [bundle],
    "config_version": version,
    "expert_registry": str(paths[0].resolve()),
    "full_phase_registry": str(paths[1].resolve()),
}
(BASE / "installed-runtime-candidate.json").write_text(json.dumps(new_config, indent=2) + "\n")
report = {
    "task": "ARCH-008",
    "status": "CANDIDATE_ONLY_REQUIRES_INDEPENDENT_REVIEW_AND_GUARDED_INSTALL",
    "observed_at": datetime.now(UTC).isoformat(),
    "production_writes": False,
    "production_activation": False,
    "overall_acceptance": "PENDING",
    "provider_calls_during_prepare": False,
    "implementation": {
        "assigned_model": "GPT-6.1 Sol",
        "assigned_reasoning_effort": "medium",
        "actual_provider_metadata": "NOT_EXPOSED",
        "identity": "/root/arch008_repair",
    },
    "checks": checks,
    "economic_scope_preserved": preserved,
    "run_versions_sha256": bundle,
    "config_version": version,
    "expected_generation": 11,
    "new_profile_revisions": 2,
    "source_sha256": basis["source_sha256"],
    "candidate_paths": [
        str(BASE / p)
        for p in [
            "producer-candidate.json",
            "installed-runtime-candidate.json",
            "qualified-manifest.json",
            "config-version-material.json",
        ]
    ],
    "activation_pending": {
        "active_until": "2026-11-30T16:00:00+00:00",
        "reason": "Official continuous activation requires matching newly installed SQL authority and producer; no activation before guarded apply.",
    },
    "historical_failures_preserved": True,
}
# Preserve complete audit values locally; public evidence uses readable digest prefixes.
private_raw = Path(".runtime/arch008-repair/candidate-preparation-raw.json")
private_raw.write_text(json.dumps(report, indent=2, default=str) + "\n")
report = json.loads(
    re.sub(
        r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])",
        lambda match: match.group(0)[:7] + "…",
        json.dumps(report, default=str),
    )
)
report["public_digest_format"] = "Seven hexadecimal characters plus ellipsis; complete values in private raw evidence."
report["exact_private_record"] = str(private_raw)
report["exact_runner_lookup"] = ".runtime/arch008-repair/pinned-runner.json"
(PUBLIC / "candidate-preparation.json").write_text(json.dumps(report, indent=2) + "\n")
print(
    json.dumps(
        {
            "status": report["status"],
            "roles_replayed": len(checks),
            "economic_scope_preserved": all(preserved.values()),
            "config_version": version,
            "bundle": bundle,
        }
    )
)
