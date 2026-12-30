"""Read-only baseline capture and local candidate manifest; never executes deployment."""

import argparse
import json
import hashlib
import plistlib
from pathlib import Path
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions

ROOT = Path("/Users/qiu/work/futures-agent-os")
HERE = Path(__file__).resolve().parent
OLD = ROOT / "evidence/arch-008/2026-11-16/resumed-validation/strategy-phase/release/manifest.reviewed.json"


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def read(p):
    return json.loads(Path(p).read_text())


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--pid", type=int, required=True)
    p.add_argument("--old-control-request", required=True)
    a = p.parse_args()
    candidate = ROOT / ".runtime/arch008-synth50-candidate"
    out = HERE / "candidate-artifacts"
    out.mkdir(exist_ok=True)
    old = read(OLD)
    cfg = read(ROOT / ".runtime/maint004/installed.json")
    reg = candidate / "qualification/experts.json"
    full = read(HERE / "baseline-full.json")
    full.pop("activation", None)
    fullpath = out / "full.json"
    fullpath.write_text(json.dumps(full, indent=2) + "\n")
    bundle = runtime_versions(reg, fullpath, ROOT / ".runtime/maint004/execution-policy.json")
    nxt = {**cfg, "binding_version": 5, "qualified_run_versions": [bundle]}
    nxt["config_version"] = digest({k: v for k, v in nxt.items() if k != "config_version"})
    (out / "installed.json").write_text(json.dumps(nxt, indent=2) + "\n")
    targets = {".runtime/maint004/experts.json": reg, ".runtime/maint004/full.json": fullpath}
    for rel in [
        "src/futures_agent_os/agent_orchestration/arch_experts.py",
        "src/futures_agent_os/agent_orchestration/arch_model_budget.py",
        "tests/contract/test_arch008_synthesis_budget.py",
    ]:
        if (candidate / rel).exists():
            targets[rel] = candidate / rel
    plist = Path(old["plist"])
    plistlib.loads(plist.read_bytes())
    unchanged = {rel: sha(ROOT / rel) for rel in old["unchanged_files"] if rel not in targets}
    for rel in old["files"]:
        if rel not in targets and (ROOT / rel).exists():
            unchanged[rel] = sha(ROOT / rel)
    for rel in [".runtime/maint004/execution-policy.json", cfg["calendar_file"].removeprefix(str(ROOT) + "/")]:
        unchanged[rel] = sha(ROOT / rel)
    m = {
        **old,
        "state": "PREPARED_ONLY_REVIEW_AND_SQL_PENDING",
        "schema": "arch008-synth50-controller/1",
        "output_directory": str(HERE / "execution"),
        "expected_old_pid": a.pid,
        "generation": 7,
        "binding_version": 4,
        "old_control_request": a.old_control_request,
        "pause_request": "arch008-synth50-20261118-pause",
        "resume_request": "arch008-synth50-20261118-resume",
        "bundle": bundle,
        "new_config_digest": digest(nxt),
        "old_installed_sha256": sha(ROOT / ".runtime/maint004/installed.json"),
        "files": {
            rel: {
                "source": str(path),
                "sha256": sha(path),
                "old_sha256": sha(ROOT / rel) if (ROOT / rel).exists() else None,
            }
            for rel, path in targets.items()
        },
        "unchanged_files": unchanged,
        "helper_hashes": {
            name: sha(HERE / name)
            for name in ["controller.py", "resume_guard.py", "check_candidate.py", "source_guard.py"]
        },
        "candidate_source_root": str(candidate / "src"),
        "real_synthesis_qualification_artifact": None,
        "independent_source_review": None,
        "independent_qualification_review": None,
        "independent_complete_release_review": None,
        "isolated_sql_full_lifecycle_evidence": None,
        "reviewed_candidate_source_sha256": sha(candidate / "src/futures_agent_os/agent_orchestration/arch_experts.py"),
        "qualified_ref": "qualification://arch008/2026-11-18/synth50-real-reviewed",
        "evidence_ref": "evidence://arch-008/2026-11-18/synth50",
        "installed_tests": [
            "tests/contract/test_arch_003_experts.py",
            "tests/contract/test_arch008_synthesis_budget.py",
        ],
        "resume": {"phase_start": "2026-11-18T02:30:00+00:00", "phase_end": "2026-11-18T03:30:00+00:00"},
    }
    m["lh_rule_sha256"] = "212a7c46395bd96a695b2b5200c2a097f1c1655f585d75ab5cfe4c19979c2a69"
    m.pop("real_strategy_qualification_artifact", None)
    (HERE / "manifest.candidate.json").write_text(json.dumps(m, indent=2) + "\n")
    print(json.dumps({"state": m["state"], "bundle": bundle, "config_version": nxt["config_version"]}))


if __name__ == "__main__":
    main()
