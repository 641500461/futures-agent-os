"""Freeze review candidate locally; never controls the pilot or changes product bytes."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
LEGACY = HERE.parents[2] / "2026-11-16/resumed-validation/strategy-phase"


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(p):
    return json.loads(p.read_text())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--finalize", type=Path)
    args = parser.parse_args()
    source_review = HERE.parent / "independent-review/source-review.json"
    review = read(source_review)
    assert review["verdict"] == "ACCEPT_BOUNDED_SOURCE_REPAIR_ONLY"
    source_item = {"path": str(source_review), "sha256": sha(source_review)}
    if args.finalize:
        plan_path = HERE / "plan.json"
        m = read(plan_path)
        approval = read(args.finalize)
        assert approval["plan_sha256"] == sha(plan_path)
        assert approval["verdict"] == "ACCEPT_BOUNDED_RELEASE_HELPER"
        assert m["reviews"] == [source_item]
        for name, row in m["files"].items():
            assert sha(Path(m["candidate"]) / name) == row["after"] == review["reviewed_files"][name]
        m["reviews"].append({"path": str(args.finalize.resolve()), "sha256": sha(args.finalize)})
        m["state"] = "REVIEWED_READY"
        (HERE / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")
        print(m["state"])
        return
    baseline = read(HERE.parent / "baseline/readback.json")
    m = read(LEGACY / "resume-current-sources/manifest.json")
    names = [
        "src/futures_agent_os/reference_market_data/proposal_reference.py",
        "src/futures_agent_os/adapters/internal_deployment.py",
        "src/futures_agent_os/agent_orchestration/arch_shadow.py",
        "src/futures_agent_os/adapters/main_market_ingress.py",
        "migrations/versions/0037_arch_008_contract_reference.py",
        "tests/contract/test_arch_008_proposal_reference.py",
        "tests/integration/test_arch_008_proposal_reference_postgresql.py",
    ]
    stage = HERE / "candidate"
    files = {}
    for name in names:
        src = ROOT / name
        dst = stage / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        files[name] = {"before": baseline["preimages"].get(name), "after": sha(dst)}
    assert {k: v["after"] for k, v in files.items()} == review["reviewed_files"]
    reviews = [source_item]
    m["unchanged"].update(review["unchanged_pins"])
    m["unchanged"]["src/futures_agent_os/adapters/pilot_current_q4.py"] = read(
        LEGACY / "resume-current-sources/manifest.json"
    )["files"]["src/futures_agent_os/adapters/pilot_current_q4.py"]["after"]
    m.update(
        state="PREPARATION_REQUIRED",
        old_pid=794,
        candidate=str(stage),
        out=str(HERE / "execution"),
        files=files,
        original_pause="arch008-reference-20261117-pause",
        control_request="arch008-reference-20261117-pause",
        resume_request="arch008-reference-20261117-resume",
        baseline_control_request=baseline["control"][0]["request_id"],
        economics=baseline["economics"],
        reviews=reviews,
        references={
            "path": str(HERE.parent / "sources/records.json"),
            "sha256": sha(HERE.parent / "sources/records.json"),
        },
        installed_tests=[
            "tests/contract/test_arch_008_proposal_reference.py",
            "tests/contract/test_pilot_current_q4.py",
            "tests/contract/test_maint004_main_ingress.py",
            "tests/contract/test_main_research_window.py",
            "tests/contract/test_arch008_strategy_phase_semantics.py",
        ],
    )
    m.pop("closed_attestation_sha256", None)
    m["helper_dependencies"] = {
        os.path.relpath(p, HERE): sha(p)
        for p in [
            HERE / "controller.py",
            HERE / "source_guard.py",
            LEGACY / "release/controller.py",
            LEGACY / "release/resume_guard.py",
        ]
    }
    (HERE / "plan.json").write_text(json.dumps(m, indent=2) + "\n")
    shutil.copy2(HERE / "plan.json", HERE / "manifest.json")
    print(json.dumps({"state": m["state"], "files": len(files), "reviews": len(reviews)}))


if __name__ == "__main__":
    main()
