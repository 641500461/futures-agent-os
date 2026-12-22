"""Read-only, offline checks for ARCH-008 preparation; no production connection."""

import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
checks = []


def check(name, passed, detail=None):
    checks.append({"check": name, "result": "PASS" if passed else "FAIL", "detail": detail})


runbook = ROOT / "docs/runbooks/ARCH008-FIELD-ACCEPTANCE.md"
links = re.findall(r"\]\(([^)]+)\)", runbook.read_text())
check("runbook local paths", all((runbook.parent / x.split("#")[0]).exists() for x in links), links)
t = json.loads((ROOT / "evidence/arch-008/session-template.json").read_text())
check(
    "unexecuted template",
    t["record_type"] == "UNEXECUTED_TEMPLATE"
    and t["observation_status"] == "NOT_STARTED"
    and all(t[x] is None for x in ("session_id", "started_at", "ended_at")),
)
check(
    "12 pending acceptance rows",
    set(t["acceptance"]) == {f"A{i:02}" for i in range(1, 13)}
    and all(x["status"] == "PENDING" and not x["evidence_refs"] for x in t["acceptance"].values()),
)
check(
    "unexecuted drills",
    all(x["status"] == "NOT_STARTED" and x["execution_authorization_ref"] is None for x in t["drills"].values()),
)
check(
    "unselected window",
    all(t["window"][x] is None for x in ("trading_date", "earliest_phase_start", "latest_phase_end")),
)
check(
    "preservation pending",
    t["retention"]["preservation_status"] == "PENDING" and t["retention"]["preserved_at"] is None,
)
p = json.loads((ROOT / "evidence/arch-008/preparation.json").read_text())
raw = ROOT / p["coordinator_preparation_snapshot"]["raw_snapshot_ref"]
r = json.loads(raw.read_text())
check(
    "saved coordinator snapshot is explicitly preparation only",
    r["transaction_read_only"] == "on"
    and r["transaction_isolation"] == "repeatable read"
    and not r["formal_observation_evidence"]
    and not r["complete_readiness_verified"]
    and bool(r["queries"]),
)
commands = [
    [".venv/bin/futures-agent-os", "operator", *x.split(), "--help"]
    for x in (
        "status",
        "service status",
        "account status",
        "account positions",
        "market context",
        "review pending",
        "lessons query",
        "market history",
        "report daily",
        "review context",
    )
]
commands += [
    [".venv/bin/python", x, "--help"]
    for x in ("scripts/arch007_installed_channel.py", "scripts/probe_arch007_owner_research.py")
]
for command in commands:
    process = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    check(
        "CLI help: " + " ".join(command),
        process.returncode == 0,
        {"exit_code": process.returncode, "runtime_connected": False},
    )
command = [
    "git",
    "diff",
    "--check",
    "--",
    "docs/ROADMAP.md",
    "docs/HANDOFF.md",
    "docs/runbooks/ARCH008-FIELD-ACCEPTANCE.md",
    "evidence/arch-008",
]
process = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
check("focused diff", process.returncode == 0, process.stdout + process.stderr)
print(
    json.dumps(
        {
            "checks": checks,
            "passed": sum(c["result"] == "PASS" for c in checks),
            "failed": sum(c["result"] == "FAIL" for c in checks),
            "link_count": len(links),
            "runtime_connected": False,
        },
        indent=2,
    )
)
raise SystemExit(any(c["result"] == "FAIL" for c in checks))
