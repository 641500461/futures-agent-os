"""Offline-only manifest preparation. Output is incomplete and refuses execution.

ROOT attaches completed independent release review / isolated lifecycle result
and changes state only after the exact final helper bytes are approved.
"""

import json
from pathlib import Path
import plistlib
from futures_agent_os.agent_orchestration.arch_shadow import digest
import hashlib

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[5]


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def artifact(p):
    p = Path(p)
    return {"path": str(p.resolve()), "sha256": sha(p)} if p.exists() else None


def main():
    assert ROOT.name == "futures-agent-os"
    output = HERE / "candidate-artifacts"
    output.mkdir(exist_ok=True)
    cfg = json.loads((HERE / "baseline-installed.json").read_text())
    candidate_root = ROOT / ".runtime/arch008-strategy-phase-candidate"
    reg = ROOT / ".runtime/arch008-strategy-phase-release/experts.candidate.json"
    full = json.loads((HERE / "baseline-full.json").read_text())
    full.pop("activation", None)
    fullpath = output / "full.candidate.json"
    fullpath.write_text(json.dumps(full, indent=2) + "\n")
    candidates = {".runtime/maint004/experts.json": reg, ".runtime/maint004/full.json": fullpath}
    for path in (
        "src/futures_agent_os/agent_orchestration/arch_experts.py",
        "tests/contract/test_arch008_strategy_phase_semantics.py",
        "tests/fixtures/arch008-expert-prompts-r1-r6-before-phase.json",
        "tests/fixtures/arch008-phase-before-14-profiles.json",
    ):
        candidates[path] = candidate_root / path
    bundle = "58743a60d6d1cecce2ab26588c683c1dd0df014939679d83dfe5d8cea4474819"
    new = {**cfg, "binding_version": 4, "qualified_run_versions": [bundle]}
    new["config_version"] = digest({k: v for k, v in new.items() if k != "config_version"})
    (output / "installed.candidate.json").write_text(json.dumps(new, indent=2) + "\n")
    oldresume = json.loads((HERE.parents[1] / "deployment/resume-manifest.json").read_text())
    plist = Path(oldresume["plist"])
    data = plistlib.loads(plist.read_bytes())
    skip = {
        ".runtime/maint004/installed.json",
        ".runtime/maint004/experts.json",
        ".runtime/maint004/full.json",
        "src/futures_agent_os/agent_orchestration/arch_experts.py",
    }
    unchanged = {p: sha(ROOT / p) for p in oldresume["source_hashes"] if p not in skip}
    unchanged[cfg["calendar_file"].removeprefix(str(ROOT) + "/")] = sha(cfg["calendar_file"])
    m = {
        "state": "PREPARED_ONLY_REVIEW_AND_SQL_PENDING",
        "schema": "arch008-strategy-phase-controller/1",
        "repository": str(ROOT),
        "output_directory": str(HERE / "execution"),
        "db_url": oldresume["db_url"],
        "label": data["Label"],
        "plist": str(plist),
        "plist_sha256": sha(plist),
        "program_arguments": data["ProgramArguments"],
        "expected_old_pid": 59918,
        "generation": 5,
        "binding_version": 3,
        "account_id": oldresume["account_id"],
        "scope": cfg["decision_scope"],
        "old_control_request": "arch008-deadline-20261116-resume",
        "pause_request": "arch008-strategy7-20261116-pause",
        "resume_request": "arch008-strategy7-20261116-resume",
        "active_until": "2026-12-10T16:00:00+00:00",
        "bundle": bundle,
        "new_config_digest": digest(new),
        "old_installed_sha256": sha(ROOT / ".runtime/maint004/installed.json"),
        "files": {
            p: {
                "source": str(source.resolve()),
                "sha256": sha(source),
                "old_sha256": sha(ROOT / p) if (ROOT / p).exists() else None,
            }
            for p, source in candidates.items()
        },
        "unchanged_files": unchanged,
        "helper_hashes": {p: sha(HERE / p) for p in ("controller.py", "resume_guard.py", "check_candidate.py")},
        "candidate_source_root": str(candidate_root / "src"),
        "real_strategy_qualification_artifact": artifact(
            HERE.parents[1] / "strategy-phase-repair/real-strategy7-qualification.json"
        ),
        "independent_source_review": artifact(
            HERE.parents[1] / "independent-review/strategy7-fixture-correction-review.json"
        ),
        "independent_qualification_review": artifact(
            HERE.parents[1] / "independent-review/strategy7-real-qualification-review.json"
        ),
        "independent_complete_release_review": None,
        "isolated_sql_full_lifecycle_evidence": None,
        "qualified_ref": "qualification://arch008/2026-11-16/strategy7-real-reviewed",
        "evidence_ref": "evidence://arch-008/2026-11-16/strategy-phase/release",
        "installed_tests": [
            "tests/contract/test_arch008_strategy_phase_semantics.py",
            "tests/contract/test_arch_008_strategy_data_graph.py",
            "tests/contract/test_arch_003_experts.py",
            "tests/contract/test_arch_007_full_phase.py",
        ],
        "resume": {"phase_start": "2026-11-16T05:30:00+00:00", "phase_end": "2026-11-16T07:00:00+00:00"},
    }
    (HERE / "manifest.candidate.json").write_text(json.dumps(m, indent=2) + "\n")
    print(
        json.dumps(
            {"state": m["state"], "new_config_version": new["config_version"], "writes": "LOCAL_EVIDENCE_FILES_ONLY"}
        )
    )


if __name__ == "__main__":
    main()
