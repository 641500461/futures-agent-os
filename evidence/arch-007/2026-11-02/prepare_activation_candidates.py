"""Prepare scoped local candidates only; no production mutation/provider calls."""

import json
import shutil
import subprocess
from pathlib import Path
from datetime import datetime, UTC
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry
from futures_agent_os.agent_orchestration.arch_shadow import digest

BASE = Path("evidence/arch-007/2026-11-02")
config = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
out = {
    "implementation_model": "gpt-6.1-sol",
    "reasoning_effort": "medium",
    "scope": "candidate files only; no DB writes, provider calls, service controls or production activation",
    "registries": {},
}
for kind, script in [("expert", "scripts/manage_arch_experts.py"), ("full_phase", "scripts/manage_arch_full_phase.py")]:
    src = Path(config[kind + "_registry"])
    dst = BASE / (kind + "-profiles-candidate.json")
    shutil.copyfile(src, dst)
    old = json.loads(src.read_text())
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
        "--active-minutes",
        "1440",
    ]
    if kind == "full_phase":
        cmd += ["--strategy-ref", config["strategy_ref"]]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    (BASE / (kind + "-candidate-activation.log")).write_text(proc.stdout + proc.stderr)
    assert proc.returncode == 0, (kind, proc.stderr)
    new = json.loads(dst.read_text())
    assert old["profiles"] == new["profiles"]
    assert {k: v for k, v in old["activation"].items() if k not in ("active_from", "active_until")} == {
        k: v for k, v in new["activation"].items() if k not in ("active_from", "active_until")
    }
    checks = {}
    for role in new["profiles"]:
        try:
            if kind == "expert":
                ExpertRegistry(dst).resolve(
                    role,
                    {"account_id": config["account_id"], "decision_scope": config["decision_scope"]},
                    datetime.now(UTC),
                )
            else:
                FullPhaseRegistry(dst).resolve(
                    role,
                    account_id=config["account_id"],
                    decision_scope=config["decision_scope"],
                    strategy_ref=config["strategy_ref"],
                    now=datetime.now(UTC),
                )
            checks[role] = "EXACT_CURRENT_IDENTITY_AND_FROZEN_RECEIPT_REPLAY_VALID"
        except Exception as e:
            checks[role] = str(e)
    assert all(v == "EXACT_CURRENT_IDENTITY_AND_FROZEN_RECEIPT_REPLAY_VALID" for v in checks.values()), checks
    out["registries"][kind] = {
        "source": str(src),
        "candidate": str(dst),
        "source_sha256": digest(old),
        "candidate_sha256": digest(new),
        "old_activation": old["activation"],
        "candidate_activation": new["activation"],
        "profiles_unchanged": True,
        "qualification_checks": checks,
        "command": cmd,
    }
Path(BASE / "activation-candidate-review.json").write_text(json.dumps(out, indent=2) + "\n")
print(json.dumps(out, indent=2))
