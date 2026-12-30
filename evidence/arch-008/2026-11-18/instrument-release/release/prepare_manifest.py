"""Prepare a reviewable release manifest; never installs or writes a database."""

import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import subprocess
from futures_agent_os.agent_orchestration.arch_shadow import digest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
CANDIDATE = ROOT / ".runtime/arch008-instrument-config-candidate"


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def proof(path):
    return {"path": str(Path(path).resolve()), "sha256": sha(path)}


def build(new_config, file_list=None):
    old = read(ROOT / ".runtime/maint004/installed.json")
    new = read(new_config)
    files = {}
    paths = (
        json.loads(Path(file_list).read_text())
        if file_list
        else [
            str(p.relative_to(CANDIDATE))
            for folder in ("src", "scripts", "migrations", "tests")
            for p in (CANDIDATE / folder).rglob("*")
            if p.is_file()
            and "__pycache__" not in p.parts
            and p.suffix in (".py", ".json")
            and (not (ROOT / p.relative_to(CANDIDATE)).exists() or sha(p) != sha(ROOT / p.relative_to(CANDIDATE)))
        ]
    )
    for rel in paths:
        source = CANDIDATE / rel
        target = ROOT / rel
        files[rel] = {
            "source": str(source),
            "sha256": sha(source),
            "old_sha256": sha(target) if target.exists() else None,
        }
    for name in ("experts", "full"):
        rel = f".runtime/maint004/{name}.json"
        source = HERE / f"baseline-{name}.json"
        files[rel] = {"source": str(source), "sha256": sha(source), "old_sha256": sha(ROOT / rel)}
    refresh_target = ".runtime/arch008-research-inputs/provider-environment-v4/research-config.json"
    refresh_source = ROOT / ".runtime/arch008-minute-bars/ag-refresh/research-config.json"
    if refresh_source.exists():
        files[refresh_target] = {
            "source": str(refresh_source),
            "sha256": sha(refresh_source),
            "old_sha256": sha(ROOT / refresh_target),
        }
    plist = Path.home() / "Library/LaunchAgents/com.qiu.futures-agent-os.event-quote-pilot.plist"
    args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    status = subprocess.run(
        ["launchctl", "print", "gui/501/com.qiu.futures-agent-os.event-quote-pilot"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    import re

    pid = int(re.search(r"^\tpid = (\d+)$", status, re.M).group(1))
    attestation = HERE / "dated-session-match.json"
    unchanged = {}
    for rel in (
        ".runtime/maint004/execution-policy.json",
        ".runtime/maint003/rules.json",
        ".runtime/maint003/grant.json",
        ".runtime/arch007-installed-runtime.json",
        ".runtime/arch007-calendar-pinned.json",
    ):
        unchanged[rel] = sha(ROOT / rel)
    return {
        "schema": "arch008-instrument-minute-controller/1",
        "state": "DRAFT_NOT_AUTHORIZED",
        "repository": str(ROOT),
        "output_directory": str(HERE / "execution"),
        "db_url": "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp",
        "label": "com.qiu.futures-agent-os.event-quote-pilot",
        "plist": str(plist),
        "plist_sha256": sha(plist),
        "program_arguments": args,
        "expected_old_pid": pid,
        "generation": 9,
        "binding_version": 5,
        "account_id": old["account_id"].removeprefix("simulation_account_"),
        "scope": old["decision_scope"],
        "old_control_request": "arch008-synth50-20261118-resume",
        "pause_request": "arch008-instrument-minute-20261118-pause",
        "resume_request": "arch008-instrument-minute-20261118-resume",
        "active_until": "2026-12-10T16:00:00+00:00",
        "bundle": old["qualified_run_versions"][0],
        "new_config_source": str(Path(new_config).resolve()),
        "new_config_digest": digest(new),
        "old_installed_sha256": sha(ROOT / ".runtime/maint004/installed.json"),
        "files": files,
        "unchanged_files": unchanged,
        "helper_hashes": {
            name: sha(HERE / name)
            for name in (
                "controller.py",
                "resume_guard.py",
                "source_guard.py",
                "check_candidate.py",
                "closed_session.py",
            )
        },
        "candidate_source_root": str(CANDIDATE / "src"),
        "qualified_ref": "qualification://arch008/existing-f43b-preserved",
        "evidence_ref": "evidence://arch-008/2026-11-18/instrument-release",
        "installed_tests": [
            "tests/contract/test_tqsdk_research_bar_worker.py",
            "tests/contract/test_arch008_pilot_startup_registry.py",
            "tests/contract/test_pilot_current_q4.py",
            "tests/contract/test_arch_008_proposal_reference.py",
        ],
        "resume": {"phase_start": "2026-11-18T07:00:00+00:00", "phase_end": "2026-11-18T12:55:00+00:00"},
        "closed_control": {**proof(attestation), "expected_date": "2026-11-18"},
        "migration_revision": "0038_arch008_instrument_scope",
        "migration_targets": [
            {
                "db_url": "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp",
                "allowed_from": ["0037_arch_008_contract_reference"],
            },
            {
                "db_url": "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
                "allowed_from": ["0036_arch_008_research_refresh"],
            },
        ],
        "post_install_commands": [
            [
                str(ROOT / ".venv/bin/python"),
                str(ROOT / "scripts/run_arch008_research_refresh.py"),
                "--config",
                str(ROOT / refresh_target),
                "--database-env-file",
                str(ROOT / ".runtime/arch008-research-inputs/refresh-db.env"),
            ]
        ]
        if refresh_source.exists()
        else [],
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--new-config", type=Path, required=True)
    p.add_argument("--file-list", type=Path)
    p.add_argument("--output", type=Path, default=HERE / "manifest.candidate.json")
    a = p.parse_args()
    a.output.write_text(json.dumps(build(a.new_config, a.file_list), indent=2) + "\n")
