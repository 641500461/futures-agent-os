"""Known-own-fence handoff only; no authority change or token disclosure."""

from datetime import datetime, UTC
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import UUID
from sqlalchemy import create_engine, text

HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "release"
spec = importlib.util.spec_from_file_location("instrument_recovery_base", BASE / "controller.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
require, read, sha = base.require, base.read, base.sha


def stamp(value):
    return (value if isinstance(value, datetime) else datetime.fromisoformat(value)).astimezone(UTC)


class Recovery(base.Controller):
    def __init__(self, manifest, *, isolated=False):
        self.r = manifest
        self.isolated = isolated
        require(
            manifest["state"] == ("ISOLATED_SYNTHETIC" if isolated else "REVIEWED_READY"), "RECOVERY_REVIEW_REQUIRED"
        )
        for item in [manifest["original_manifest"], manifest["ownership_attestation"], *manifest.get("reviews", [])]:
            require(sha(item["path"]) == item["sha256"], "RECOVERY_REVIEWED_INPUT_CHANGED")
        require(isolated or len(manifest.get("reviews", [])) >= 1, "INDEPENDENT_RECOVERY_REVIEW_REQUIRED")
        require(sha(HERE / "controller.py") == manifest["controller_sha256"], "RECOVERY_HELPER_CHANGED")
        self.m = read(manifest["original_manifest"]["path"])
        self.original_files = json.loads(json.dumps(self.m["files"]))
        self.root = Path(self.m["repository"])
        self.out = Path(manifest["output_directory"])
        self.out.mkdir(parents=True, exist_ok=True)
        self.config = read(BASE / "baseline-installed.json")
        self.next_config = read(self.root / ".runtime/maint004/installed.json")
        self.attest = read(manifest["ownership_attestation"]["path"])
        require(self.attest["schema"] == "arch008-owned-fence-continuation/1", "OWNED_FENCE_ATTESTATION_REQUIRED")
        require(self.attest["db_url"] == self.m["db_url"], "ATTESTED_DATABASE_CHANGED")
        require(self.attest["original_controller_lock_key"] == base.CONTROL_LOCK_KEY, "COORDINATION_LOCK_CHANGED")
        require(
            base.digest(self.next_config) == self.attest["installed_config_sha256"] == self.m["new_config_digest"],
            "INSTALLED_CONFIG_CHANGED",
        )
        require(
            self.next_config["binding_version"] == 6 and self.attest["producer"]["generation"] == 11,
            "EXACT_CONTINUATION_REQUIRED",
        )
        for name, expected in self.m["helper_hashes"].items():
            require(sha(BASE / name) == expected, "ORIGINAL_HELPER_CHANGED")
        item = self.attest["original_controller_execution"]
        require(sha(item["path"]) == item["sha256"], "ORIGINAL_EXECUTION_CHANGED")
        lines = [json.loads(line) for line in Path(item["path"]).read_text().splitlines()]
        fence = [line for line in lines if line.get("phase") == "fence-committed"]
        require(
            len(fence) == 1 and stamp(fence[0]["at"]) == stamp(self.attest["fence_committed_at"]),
            "ORIGINAL_FENCE_EVENT_CHANGED",
        )
        self.control = base.LaunchdServiceControl(label=self.m["label"], plist=Path(self.m["plist"]))
        self.port = base.OperatorPort()
        self.processor = base.OperatorProcessor()
        self.guard = base.load_module("recovery_resume_guard", BASE / "resume_guard.py")
        self.source_guard = base.load_module("recovery_source_guard", BASE / "source_guard.py")
        self.closed_guard = base.load_module("recovery_closed_guard", BASE / "closed_session.py")
        self.baseline = self.attest["economics"]
        self.generation = 11
        self.stage = "active"
        self.token = None
        self.pid = None
        self.recovery_stage = "new"
        patch = manifest["patch"]
        require(
            patch["target"] == "src/futures_agent_os/adapters/pilot_startup_registry.py", "STARTUP_IDENTITY_PATCH_ONLY"
        )
        require(
            sha(patch["source"]) == patch["sha256"]
            and self.original_files[patch["target"]]["sha256"] == patch["old_sha256"],
            "EXACT_REVIEWED_STARTUP_PATCH_REQUIRED",
        )
        self.m["files"][patch["target"]] = {
            **self.m["files"][patch["target"]],
            "source": patch["source"],
            "sha256": patch["sha256"],
        }
        for proof in manifest.get("test_files", []):
            require(sha(proof["path"]) == proof["sha256"], "REVIEWED_TEST_CHANGED")

    def lock_owners(self, c):
        return (
            c.execute(
                text("""SELECT pid FROM pg_locks WHERE locktype='advisory' AND granted
            AND database=(SELECT oid FROM pg_database WHERE datname=current_database())
            AND classid=:hi AND objid=:lo AND objsubid=1 ORDER BY pid"""),
                {"hi": base.CONTROL_LOCK_KEY >> 32, "lo": base.CONTROL_LOCK_KEY & 0xFFFFFFFF},
            )
            .scalars()
            .all()
        )

    def facts(self, c, *, cleared=False):
        base.lock_account(c, UUID(self.m["account_id"]))
        require(
            c.execute(text("SELECT current_database()")).scalar_one() == base.make_url(self.m["db_url"]).database,
            "WRONG_DATABASE",
        )
        ctl = (
            c.execute(
                text(
                    "SELECT paused,request_id,stop_token,stop_requested_at FROM fao.grok_operator_control WHERE singleton FOR UPDATE"
                )
            )
            .mappings()
            .one()
        )
        require(ctl["paused"] and ctl["request_id"] == self.attest["control"]["request_id"], "CURRENT_PAUSE_CHANGED")
        if cleared:
            require(ctl["stop_token"] is None, "UNKNOWN_FENCE_PRESENT")
        else:
            require(
                ctl["stop_token"] is not None
                and hashlib.sha256(str(ctl["stop_token"]).encode()).hexdigest()
                == self.attest["control"]["fence_sha256"]
                and stamp(ctl["stop_requested_at"]) == stamp(self.attest["control"]["stop_requested_at"]),
                "KNOWN_OWN_FENCE_CHANGED",
            )
        require(
            stamp(self.attest["original_pause"]["processed_at"])
            <= stamp(self.attest["control"]["stop_requested_at"])
            <= stamp(self.attest["fence_committed_at"])
            <= stamp(self.attest["observed_at"]),
            "OWNERSHIP_CHRONOLOGY_INVALID",
        )
        pause = dict(
            c.execute(
                text(
                    "SELECT request_id,command,status,payload,content_sha256,processed_at FROM fao.grok_operator_command WHERE request_id=:r"
                ),
                {"r": self.m["pause_request"]},
            )
            .mappings()
            .one()
        )
        expected = self.attest["original_pause"]
        require(
            all(pause[k] == expected[k] for k in ("request_id", "command", "status", "payload", "content_sha256"))
            and stamp(pause["processed_at"]) == stamp(expected["processed_at"]),
            "ORIGINAL_CANONICAL_PAUSE_CHANGED",
        )
        producer = dict(
            c.execute(
                text(
                    "SELECT account_id::text,decision_scope,producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id=:id AND decision_scope=:s"
                ),
                {"id": self.m["account_id"], "s": self.m["scope"]},
            )
            .mappings()
            .one()
        )
        require(producer == self.attest["producer"], "PRODUCER_CHANGED")
        mode = dict(
            c.execute(
                text(
                    "SELECT binding_id::text,version,run_versions_sha256 FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1"
                ),
                {"id": self.next_config["binding_id"]},
            )
            .mappings()
            .one()
        )
        require(mode == self.attest["mode"], "MODE_BINDING_CHANGED")
        require(
            c.execute(text("SELECT count(*) FROM fao.grok_operator_command WHERE status='PENDING'")).scalar_one() == 0,
            "UNRELATED_PENDING_COMMAND",
        )
        require(
            c.execute(
                text("SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')")
            ).scalar_one()
            == 0,
            "WORKING_ORDER_PRESENT",
        )
        require(c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0, "POSITION_PRESENT")
        require(base.economics(c) == self.baseline, "ECONOMICS_CHANGED")
        base.authority_cutoff(
            c, self.next_config, datetime.fromisoformat(self.m["active_until"]), datetime.now(UTC), self.m["bundle"]
        )
        require(
            base.digest(read(self.root / ".runtime/maint004/installed.json")) == self.attest["installed_config_sha256"],
            "INSTALLED_CONFIG_CHANGED",
        )
        return ctl["stop_token"]

    def images(self, patched):
        if patched:
            return self.file_identity(True)
        files = self.m["files"]
        self.m["files"] = self.original_files
        try:
            self.file_identity(True)
        finally:
            self.m["files"] = files

    def accept_known_fence(self, c):
        require(self.recovery_stage == "new", "HANDOFF_ALREADY_USED")
        require(not self.pid_exists(self.attest["original_controller_os_pid"]), "ORIGINAL_CONTROLLER_STILL_ALIVE")
        require(
            self.lock_owners(c) == [c.execute(text("SELECT pg_backend_pid()")).scalar_one()],
            "EXCLUSIVE_HANDOFF_LOCK_REQUIRED",
        )
        self.offline()
        require(all(not self.pid_exists(pid) for pid in self.r["failed_pids"]), "FAILED_SERVICE_PID_PRESENT")
        self.images(False)
        self.token = self.facts(c)
        self.recovery_stage = "owned"

    def patch(self):
        self.offline()
        self.images(False)
        item = self.r["patch"]
        target = self.root / item["target"]
        backup = self.out / "startup-before.py"
        backup.write_bytes(target.read_bytes())
        temp = target.with_name(target.name + ".reviewed-recovery-tmp")
        with temp.open("xb") as stream:
            stream.write(Path(item["source"]).read_bytes())
        require(sha(temp) == item["sha256"], "PATCH_COPY_CHANGED")
        os.replace(temp, target)
        self.images(True)

    def verify(self):
        self.offline()
        self.images(True)
        env = dict(os.environ, PYTHONPATH=str(self.root / "src"))
        argv = [str(self.root / ".venv/bin/python"), "-m", "pytest", *[p["path"] for p in self.r["test_files"]], "-q"]
        result = subprocess.run(argv, cwd=self.root, env=env, capture_output=True, text=True, timeout=120)
        (self.out / "installed-startup-tests.log").write_text(result.stdout + result.stderr)
        require(result.returncode == 0, "RECOVERED_SOURCE_TESTS_FAILED")

    def run_recovery(self, c, commands):
        phases = ["take-owned-fence", "patch", "verify", "start", "clear-stop", "check-sources", "resume"]
        for raw in commands:
            action = raw.strip()
            if action == "exit":
                return
            if action == "check-sources" and phases == ["resume"]:
                self.images(True)
                self.check_sources(c)
                continue
            require(phases and action == phases[0], "WRONG_RECOVERY_PHASE")
            if action == "check-sources":
                self.images(True)
                self.check_sources(c)
            elif action == "resume":
                self.images(True)
                try:
                    with base.transaction(c):
                        self.facts(c, cleared=True)
                        self.locked(c, fence=False)
                        self.resume(c)
                except self.guard.ResumeGuardError as error:
                    if str(error) not in self.readiness_codes:
                        raise
                    self.emit(
                        "resume-readiness-refused", blocker=str(error), paused=True, fenced=False, phase_advanced=False
                    )
                    continue
                self.stage = "resumed"
            elif action == "verify":
                self.verify()
            else:
                with base.transaction(c):
                    if action == "take-owned-fence":
                        self.accept_known_fence(c)
                    else:
                        self.facts(c)
                        self.locked(c)
                        if action == "patch":
                            self.patch()
                        elif action == "start":
                            self.offline()
                            self.images(True)
                            require(self.port.service_guard(c, "start")["allowed"], "START_GUARD_REJECTED")
                            self.before = (self.root / ".runtime/maint004/service.log").stat()
                            self.started_time = datetime.now(UTC)
                            self.control.start()
                        elif action == "clear-stop":
                            self.images(True)
                            self.only_launch()
                            if self.started_offset() is None:
                                self.emit("awaiting-started", paused=True, fenced=True)
                                continue
                            self.configured_guard()
                            self.guard.service_readiness(c, self.guard.database_now(c))
                            reply = self.current_sources(c)
                            self.validate_sources(reply, self.guard.database_now(c))
                            base.clear_stop(c, self.token)
                            self.facts(c, cleared=True)
                            self.only_launch()
                if action == "start":
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        state = self.control.status()
                        if state["running"] and state["pid"]:
                            self.pid = state["pid"]
                            break
                        time.sleep(0.1)
                    require(self.pid and self.pid not in self.r["failed_pids"], "NEW_SERVICE_PID_REQUIRED")
                    self.only_launch()
                    self.stage = "started"
                if action == "clear-stop":
                    self.token = None
                    self.stage = "cleared"
            phases.pop(0)
            self.recovery_stage = action
            self.emit(
                "startup-recovery-" + action,
                pid=self.pid,
                paused=action != "resume",
                fenced=self.token is not None,
                generation=self.generation,
            )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--manifest", type=Path, required=True)
    p.add_argument("--execute-reviewed-phases", action="store_true", required=True)
    a = p.parse_args()
    worker = Recovery(read(a.manifest))
    require(Path.cwd() == worker.root, "WRONG_CWD")
    with create_engine(worker.m["db_url"], hide_parameters=True).connect() as c:
        require(
            c.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": base.CONTROL_LOCK_KEY}).scalar_one(),
            "ORIGINAL_OR_OTHER_CONTROLLER_STILL_OWNS_LOCK",
        )
        c.commit()
        try:
            worker.run_recovery(c, sys.stdin)
        finally:
            c.rollback()
            c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": base.CONTROL_LOCK_KEY})
            c.commit()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "REFUSED_KEEP_KNOWN_FENCE_AND_PAUSE",
                    "code": str(error) if isinstance(error, base.Gate) else type(error).__name__,
                }
            ),
            flush=True,
        )
        raise SystemExit(1)
