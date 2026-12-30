"""Independent read-only release identity and paired-clock probes. No SQL/service calls."""

import importlib.util
import json
import hashlib
import os
from pathlib import Path
from datetime import datetime, UTC, timedelta
from copy import deepcopy
from types import SimpleNamespace
from test_pilot_current_q4 import build_pair
from futures_agent_os.adapters.pilot_current_q4 import paired_read
from futures_agent_os.agent_orchestration.arch_shadow import digest

root = Path.cwd()
here = root / "evidence/arch-008/2026-11-18/synth50/release"


def read(p):
    return json.loads(Path(p).read_text())


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mod = load("independent_release_controller", here / "controller.py")
sg = load("independent_pair_guard", here / "source_guard.py")
m = read(here / "manifest.candidate.json")
hashes = read(here / "final-helper-hashes.json")
for name, h in hashes.items():
    assert hashlib.sha256((here / name).read_bytes()).hexdigest() == h
for name, h in m["helper_hashes"].items():
    assert h == hashes[name]
for rel, h in m["unchanged_files"].items():
    assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == h
for rel, item in m["files"].items():
    assert hashlib.sha256(Path(item["source"]).read_bytes()).hexdigest() == item["sha256"]
    assert (hashlib.sha256((root / rel).read_bytes()).hexdigest() if (root / rel).exists() else None) == item[
        "old_sha256"
    ]
old = read(root / ".runtime/maint004/installed.json")
new = read(here / "candidate-artifacts/installed.json")
assert new["binding_version"] == 5 and old["binding_version"] == 4 and m["generation"] == 7
assert {k: v for k, v in new.items() if k not in ["binding_version", "qualified_run_versions", "config_version"]} == {
    k: v for k, v in old.items() if k not in ["binding_version", "qualified_run_versions", "config_version"]
}
assert new["qualified_run_versions"] == [m["bundle"]] and digest(new) == m["new_config_digest"]
assert m["active_until"] == "2026-12-10T16:00:00+00:00"
ingress, rules, _ = build_pair(day=datetime(2026, 11, 18).date())
initial = datetime(2026, 11, 18, 2, 31, 3, tzinfo=UTC)
# Build ordinary fixture then shift only source observations into frozen release phase.
reply = paired_read(ingress, new["config_version"], rules, datetime(2026, 11, 18, 2, 1, 3, tzinfo=UTC))
reply.update(
    cutoff=initial.isoformat(),
    schedulers={i: {"thread_alive": True, "error_present": False} for i in old["instruments"]},
)
for row in reply["sources"]:
    row.update(phase_start=m["resume"]["phase_start"], phase_end=m["resume"]["phase_end"])
    for key in ["event_time", "available_time", "ingested_at", "as_of"]:
        row[key] = (initial - timedelta(milliseconds=1)).isoformat()
ctl = object.__new__(mod.Controller)
ctl.isolated = False
ctl.m = m
ctl.config = old
ctl.next_config = new
ctl.pid = os.getpid()
ctl.started_time = initial - timedelta(minutes=1)
ctl.source_guard = sg
ctl.guard = SimpleNamespace(ResumeGuardError=ValueError)
assert ctl.validate_sources(reply, initial + timedelta(milliseconds=1))["proof"]["execution_authority"] is False
passes = ["valid_after_materialization"]
for name in [
    "dead_main",
    "main_error",
    "missing_main",
    "wrong_pid",
    "clock_before_materialization",
    "postwrite_stale",
    "before_frozen_window",
    "end_frozen_window",
    "wrong_frozen_phase",
]:
    r = deepcopy(reply)
    at = initial + timedelta(milliseconds=1)
    if name == "dead_main":
        r["schedulers"]["DCE.LH2701"]["thread_alive"] = False
    if name == "main_error":
        r["schedulers"]["DCE.I2701"]["error_present"] = True
    if name == "missing_main":
        r["schedulers"].pop("DCE.LH2701")
    if name == "wrong_pid":
        r["pid"] += 1
    if name == "clock_before_materialization":
        at = initial - timedelta(microseconds=1)
    if name == "postwrite_stale":
        at = initial + timedelta(seconds=31)
    if name == "before_frozen_window":
        at = datetime(2026, 11, 18, 2, 29, tzinfo=UTC)
    if name == "end_frozen_window":
        at = datetime(2026, 11, 18, 3, 30, tzinfo=UTC)
    if name == "wrong_frozen_phase":
        r["sources"][0]["phase_end"] = "2026-11-18T07:00:00+00:00"
    try:
        ctl.validate_sources(r, at)
    except ValueError, mod.Gate:
        passes.append(name)
    else:
        raise AssertionError(name)
print(
    json.dumps(
        {
            "status": "PASS_READONLY_RELEASE_PROBES",
            "boundary_checks": passes,
            "helper_hashes": hashes,
            "bundle": m["bundle"],
            "binding": "4→5",
            "generation": "7→8 PAUSED_NEW_OPEN→9 ACTIVE",
            "config_version": new["config_version"],
        },
        indent=2,
    )
)
