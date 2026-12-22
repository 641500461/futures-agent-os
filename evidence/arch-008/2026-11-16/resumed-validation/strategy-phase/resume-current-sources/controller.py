"""Source-only installation on the exact already-paused g7 pilot, and independent paired-source resume."""

from __future__ import annotations
from contextlib import contextmanager
from datetime import UTC, datetime, time as wall_time
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from futures_agent_os.adapters.grok_operator import OperatorPort
from futures_agent_os.adapters.grok_service_control import (
    CONTROL_LOCK_KEY,
    LaunchdServiceControl,
    request_stop,
    clear_stop,
)
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff
from futures_agent_os.decision.producer_fence import lock_account

HERE = Path(__file__).resolve().parent


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(p):
    return json.loads(p.read_bytes())


class Gate(ValueError):
    pass


def require(value, code):
    if not value:
        raise Gate(code)


guard = load(HERE.parent / "release/resume_guard.py", "arch008_existing_resume_guard")
phase = load(HERE.parent / "release/controller.py", "arch008_existing_release_control")
source = load(HERE / "source_guard.py", "arch008_maintenance_proof")


def now(c):
    return c.execute(text("SELECT clock_timestamp()")).scalar_one()


@contextmanager
def coordination(c):
    require(
        c.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": CONTROL_LOCK_KEY}).scalar_one(),
        "ANOTHER_CONTROLLER",
    )
    c.commit()
    try:
        yield
    finally:
        c.rollback()
        c.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": CONTROL_LOCK_KEY})
        c.commit()


class Deployment:
    def __init__(self, m):
        self.m = m
        for name, expected in m["helper_dependencies"].items():
            require(sha(HERE / name) == expected, "FROZEN_HELPER_DEPENDENCY_CHANGED")
        self.root = Path(m["repository"])
        self.out = Path(m["out"])
        self.launch = LaunchdServiceControl(label=m["label"], plist=Path(m["plist"]))
        self.cfg = read(self.root / ".runtime/maint004/installed.json")
        self.token = None
        self.pid = None
        self.before = None
        self.started = None
        self.port = OperatorPort()
        self.ready_file = self.out / "cleared.json"
        guard.configure(
            {
                **m,
                "pause_request": m["control_request"],
                "process_started_after": "2000-01-01T00:00:00+00:00",
                "instruments": ["DCE.LH2701", "DCE.I2701"],
            }
        )

    def emit(self, action, **data):
        item = {"at": datetime.now(UTC).isoformat(), "phase": action, **data}
        line = json.dumps(item, default=str)
        print(line, flush=True)
        with (self.out / "execution.jsonl").open("a") as f:
            f.write(line + "\n")

    def files(self, installed):
        require(sha(self.launch.plist) == self.m["plist_sha256"], "PLIST_CHANGED")
        plist = plistlib.loads(self.launch.plist.read_bytes())
        require(
            plist["Label"] == self.m["label"] and plist["ProgramArguments"] == self.m["program_arguments"],
            "WRONG_TARGET",
        )
        for name, digest in self.m["unchanged"].items():
            require(sha(self.root / name) == digest, "INSTALLED_IDENTITY_CHANGED")
        for name, row in self.m["files"].items():
            file = self.root / name
            require(
                (sha(file) if file.exists() else None) == row["after" if installed else "before"],
                "PRODUCT_BYTES_CHANGED",
            )
            require(sha(Path(self.m["candidate"]) / name) == row["after"], "CANDIDATE_CHANGED")
        require(
            self.cfg["config_version"] == self.m["config_version"]
            and self.cfg["binding_version"] == 4
            and self.cfg["qualified_run_versions"] == [self.m["bundle"]]
            and self.cfg["real_routing_enabled"] is False
            and set(self.cfg["instruments"]) == {"DCE.I2701", "DCE.LH2701"},
            "WRONG_INSTALLED_CONFIG",
        )

    def facts(self, c, *, locked, allow_completed=False):
        require(c.execute(text("SELECT current_database()")).scalar_one() == self.m["database_name"], "WRONG_DATABASE")
        acct = UUID(self.m["account_id"])
        if locked:
            lock_account(c, acct)
        require(
            c.execute(text("SELECT account_id FROM fao.grok_simulation_account WHERE singleton")).scalar_one() == acct,
            "WRONG_ACCOUNT",
        )
        prod = c.execute(
            text("""SELECT producer_id,config_version,generation,state FROM fao.arch_producer_binding
                                 WHERE account_id=:id AND decision_scope=:s"""),
            {"id": acct, "s": self.m["scope"]},
        ).one()
        require(tuple(prod) == ("internal-main", self.m["config_version"], 7, "ACTIVE"), "PRODUCER_CHANGED")
        require(phase.economics(c) == self.m["economics"], "ECONOMICS_CHANGED")
        ctl = dict(
            c.execute(
                text(
                    """SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"""
                )
            )
            .mappings()
            .one()
        )
        if self.token is None:
            require(not ctl["fenced"], "UNKNOWN_FENCE")
        else:
            require(
                c.execute(
                    text("SELECT stop_token=:t FROM fao.grok_operator_control WHERE singleton"), {"t": self.token}
                ).scalar_one(),
                "OWN_FENCE_CHANGED",
            )
        require(
            (ctl["paused"] and ctl["request_id"] == self.m["control_request"])
            or (allow_completed and not ctl["paused"] and ctl["request_id"] == self.m["resume_request"]),
            "WRONG_CONTROL",
        )
        if locked:
            c.execute(text("LOCK TABLE fao.grok_operator_command IN SHARE ROW EXCLUSIVE MODE"))
        require(
            not c.execute(
                text("SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE status='PENDING')")
            ).scalar_one(),
            "PENDING_COMMAND",
        )
        require(
            c.execute(
                text(
                    "SELECT command='pause' AND status='COMPLETED' FROM fao.grok_operator_command WHERE request_id=:r"
                ),
                {"r": self.m["original_pause"]},
            ).scalar_one(),
            "WRONG_PAUSE_COMMAND",
        )
        if ctl["paused"]:
            require(
                not c.execute(
                    text("SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE request_id=:r)"),
                    {"r": self.m["resume_request"]},
                ).scalar_one(),
                "RESUME_ALREADY_USED",
            )
            require(self.port.service_guard(c, "stop")["allowed"], "NOT_FLAT_PAUSED")
        authority_cutoff(c, self.cfg, datetime.fromisoformat(self.m["active_until"]), now(c), self.m["bundle"])
        return ctl

    def pid_exists(self, pid):
        return subprocess.run(["ps", "-p", str(pid), "-o", "pid="], capture_output=True).returncode == 0

    def offline(self):
        require(
            not self.launch.status()["loaded"] and not self.pid_exists(self.m["old_pid"]), "OLD_SERVICE_NOT_OFFLINE"
        )

    def only_launch(self):
        require(self.launch.status()["running"] and self.launch.status()["pid"] == self.pid, "NEW_PID_CHANGED")
        r = self.launch.runner(["launchctl", "print", self.launch.target])
        require(
            r.returncode == 0
            and re.search(r"^\truns = 1$", r.stdout, re.M)
            and re.search(rf"^\tpid = {self.pid}$", r.stdout, re.M),
            "FIRST_LAUNCH_CHANGED",
        )

    def install(self):
        backup = self.out / "before"
        backup.mkdir()
        staged = []
        for name, row in self.m["files"].items():
            original = self.root / name
            if row["before"]:
                saved = backup / name
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(original, saved)
                require(sha(saved) == row["before"], "BACKUP_FAILED")
            tmp = original.with_name(original.name + ".q4-install-tmp")
            with tmp.open("xb") as f:
                f.write((Path(self.m["candidate"]) / name).read_bytes())
            require(sha(tmp) == row["after"], "INSTALL_COPY_FAILED")
            staged.append((tmp, original))
        for tmp, file in staged:
            os.replace(tmp, file)
        self.files(True)

    def verify(self):
        env = dict(os.environ, PYTHONPATH=str(self.root / "src"))
        tests = [
            "test_pilot_current_q4",
            "test_maint004_main_ingress",
            "test_main_calendar_identity",
            "test_main_research_window",
            "test_maint003_ram_snapshot",
            "test_arch008_pilot_startup_registry",
            "test_arch008_strategy_phase_semantics",
        ]
        with (self.out / "installed-tests.log").open("w") as f:
            result = subprocess.run(
                [str(self.root / ".venv/bin/python"), "-m", "pytest", *[f"tests/contract/{t}.py" for t in tests]],
                env=env,
                cwd=self.root,
                stdout=f,
                stderr=subprocess.STDOUT,
                timeout=180,
            )
        require(result.returncode == 0, "INSTALLED_TESTS_FAILED")

    def deploy(self, c, commands):
        steps = ["preflight", "stop", "install", "verify-installed", "start", "clear-stop"]
        self.emit("ready", commands=steps + ["exit"])
        for raw in commands:
            action = raw.strip()
            if action == "exit":
                return
            require(steps and action == steps[0], "WRONG_PHASE")
            self.files(action in ("verify-installed", "start", "clear-stop"))
            if action == "stop":
                with phase.transaction(c):
                    self.facts(c, locked=True)
                    require(self.launch.status()["pid"] == self.m["old_pid"], "OLD_PID_CHANGED")
                    g, self.token = request_stop(c)
                    require(g["allowed"] and self.token, "STOP_GUARD_REJECTED")
                self.emit("own-fence-committed", fenced=True, paused=True)
            with phase.transaction(c):
                self.facts(c, locked=True)
                if action == "preflight":
                    require(
                        self.launch.status()["running"] and self.launch.status()["pid"] == self.m["old_pid"],
                        "OLD_PID_CHANGED",
                    )
                    require(not self.ready_file.exists() and not (self.out / "before").exists(), "ALREADY_ATTEMPTED")
                elif action == "stop":
                    require(self.launch.status()["pid"] == self.m["old_pid"], "OLD_PID_CHANGED")
                    self.launch.stop()
                    end = time.monotonic() + 20
                    while (
                        self.launch.status()["loaded"] or self.pid_exists(self.m["old_pid"])
                    ) and time.monotonic() < end:
                        time.sleep(0.2)
                    self.offline()
                elif action in ("install", "verify-installed", "start"):
                    self.offline()
                    if action == "install":
                        self.install()
                    if action == "start":
                        require(self.port.service_guard(c, "start")["allowed"], "START_REJECTED")
                        self.before = (self.root / ".runtime/maint004/service.log").stat()
                        self.started = now(c)
                        self.launch.start()
                elif action == "clear-stop":
                    self.only_launch()
                    offset = phase.Controller.started_offset(self)
                    if offset is None:
                        self.emit("awaiting-new-STARTED", paused=True, fenced=True)
                        continue
                    clear_stop(c, self.token)
                    require(
                        c.execute(
                            text("SELECT paused AND stop_token IS NULL FROM fao.grok_operator_control WHERE singleton")
                        ).scalar_one(),
                        "CLEAR_FAILED",
                    )
                    self.only_launch()
            if action == "verify-installed":
                self.verify()
                self.files(True)
            if action == "start":
                end = time.monotonic() + 30
                while time.monotonic() < end:
                    state = self.launch.status()
                    if state["running"] and state["pid"]:
                        self.pid = state["pid"]
                        break
                    time.sleep(0.2)
                require(self.pid and self.pid != self.m["old_pid"], "NEW_PID_REQUIRED")
                self.only_launch()
            if action == "clear-stop":
                self.token = None
                with self.ready_file.open("x") as f:
                    json.dump(
                        {
                            "pid": self.pid,
                            "started_after": self.started.isoformat(),
                            "offset": offset,
                            "paused": True,
                            "fenced": False,
                            "config": self.m["config_version"],
                        },
                        f,
                    )
            steps.pop(0)
            self.emit(action, paused=True, fenced=self.token is not None, pid=self.pid)

    def read_source(self):
        from futures_agent_os.adapters.pilot_current_q4 import fetch_pair

        return fetch_pair(self.root / ".runtime/maint004", self.pid)

    def main_health(self, reply=None):
        if reply is None:
            from futures_agent_os.adapters.pilot_current_q4 import fetch_pair

            reply = fetch_pair(self.root / ".runtime/maint004", self.pid, health_only=True)
            require(reply["kind"] == "MAINTENANCE_MAIN_STATUS", "WRONG_HEALTH_REPLY")
        require(
            reply["pid"] == self.pid
            and reply["account_id"] == self.cfg["account_id"]
            and reply["scope"] == self.m["scope"]
            and reply["config_version"] == self.m["config_version"],
            "WRONG_HEALTH_IDENTITY",
        )
        statuses = reply["schedulers"]
        require(
            set(statuses) == set(self.cfg["instruments"])
            and all(s["thread_alive"] is True and s["error_present"] is False for s in statuses.values()),
            "MAIN_SCHEDULER_UNHEALTHY",
        )
        return statuses

    def gate(self, reply, at):
        self.main_health(reply)
        return source.validate_pair(
            reply,
            pid=self.pid,
            scope=self.m["scope"],
            account_id=self.m["account_id"],
            config_version=self.m["config_version"],
            process_started=self.started,
            now=at,
            lh_rule_sha256=self.m["lh_rule_sha256"],
        )

    def closed(self, c):
        attest = HERE / "dated-session-match.json"
        require(sha(attest) == self.m["closed_attestation_sha256"], "DATED_ATTESTATION_CHANGED")
        proof = source.closed_session_proof(read(attest), now(c))
        c.execute(text("SET LOCAL ROLE fao_agent_worker"))
        for item in proof["source_metadata"]:
            row = c.execute(
                text("""SELECT a.content->>'calendar_source_ref',a.content->>'instrument',
                a.content->>'trading_date',r.trigger_origin,pc.content->'producer_claim'
                FROM agent_shadow.artifact a JOIN agent_checkpoint.v3_autonomy_workflow_run r ON r.run_id=a.run_id
                JOIN agent_shadow.expert_trace pc ON pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim'
                WHERE a.run_id=:rid AND a.kind='SNAPSHOT' AND a.content_sha256=:sha"""),
                {"rid": item["run_id"], "sha": item["artifact_sha256"]},
            ).one()
            require(
                row[0] == item["product_source_ref"]
                and row[1] == item["instrument"]
                and row[2] == "2026-11-16"
                and row[3] in ("SCHEDULE", "MARKET")
                and row[4]
                == {
                    "account_id": self.m["account_id"],
                    "decision_scope": self.m["scope"],
                    "producer_id": "internal-main",
                    "generation": 7,
                    "config_version": self.m["config_version"],
                },
                "DATED_PRODUCT_COMMITMENT_MISMATCH",
            )
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        service = (
            c.execute(text("SELECT status,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"))
            .mappings()
            .one()
        )
        reasons = (
            c.execute(text("SELECT reason FROM fao.grok_simulation_outage WHERE ended_at IS NULL")).scalars().all()
        )
        require(
            service["status"] in ("RUNNING", "RECOVERING")
            and (service["last_quote_at"] is None or service["last_quote_at"] <= proof["last_day_phase_ended"])
            and all(reason == "SERVICE_RESTART_GAP" for reason in reasons),
            "UNEXPLAINED_SERVICE_STATE",
        )
        return {
            **proof,
            "service": dict(service),
            "open_outage_reasons": reasons,
            "main_schedulers": self.main_health(),
        }

    def readiness(self, c, *, execute, closed=False):
        self.files(True)
        installed = read(self.ready_file)
        require(
            installed["paused"] and not installed["fenced"] and installed["config"] == self.m["config_version"],
            "WRONG_INSTALLATION",
        )
        self.pid = installed["pid"]
        self.started = datetime.fromisoformat(installed["started_after"])
        self.only_launch()
        proof = {"kind": "MAINTENANCE_PREFLIGHT", "ordinary_natural_run": False, "execute": execute}
        with c.begin():
            if not execute:
                c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            c.execute(text("SET LOCAL ROLE fao_business_owner"))
            c.execute(text("SET LOCAL lock_timeout='5s'"))
            c.execute(text("SET LOCAL statement_timeout='10s'"))
            control = self.facts(c, locked=execute, allow_completed=True)
            if not control["paused"]:
                cmd = c.execute(
                    text("SELECT command,status FROM fao.grok_operator_command WHERE request_id=:r"),
                    {"r": self.m["resume_request"]},
                ).one()
                require(tuple(cmd) == ("resume", "COMPLETED"), "RESUME_NOT_COMPLETED")
                self.emit("already-completed", no_new_effect=True)
                return
            service_started = c.execute(
                text("SELECT started_at FROM fao.grok_simulation_service WHERE singleton")
            ).scalar_one()
            require(self.started <= service_started <= now(c), "CURRENT_SERVICE_START_NOT_CONFIRMED")
            if closed:
                proof["source"] = self.closed(c)
            else:
                guard.service_readiness(c, now(c))
                reply = self.read_source()
                proof["source"] = self.gate(reply, now(c))
            self.only_launch()
            if closed:
                source.closed_session_proof(read(HERE / "dated-session-match.json"), now(c))
            else:
                self.gate(reply, now(c))
            if execute:
                receipt = self.out / ("before-resume-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
                with receipt.open("x") as stream:
                    json.dump(
                        {**proof, "prewrite_validated": True, "commit": "NOT_ATTEMPTED"}, stream, default=str, indent=2
                    )
                proof["prewrite_receipt"] = str(receipt)
                guard.consume_exact_resume(c, control)
                require(
                    c.execute(
                        text(
                            "SELECT NOT paused AND stop_token IS NULL AND request_id=:r FROM fao.grok_operator_control WHERE singleton"
                        ),
                        {"r": self.m["resume_request"]},
                    ).scalar_one(),
                    "RESUME_READBACK_FAILED",
                )
            self.only_launch()
            self.main_health()
            if closed:
                self.closed(c)
            else:
                guard.service_readiness(c, now(c))
                self.gate(reply, now(c))
            path = self.out / ("maintenance-pair-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
            with path.open("x") as f:
                json.dump({**proof, "commit": "NOT_YET_OBSERVED"}, f, indent=2, default=str)
        self.emit("canonical-resume-committed" if execute else "check-complete", proof=str(path), paused=not execute)


def main():
    require(
        sys.argv[1:] in (["--deploy"], ["--check"], ["--resume"], ["--check-closed"], ["--resume-closed"]),
        "EXPLICIT_MODE_REQUIRED",
    )
    action = sys.argv[1]
    if action.endswith("-closed"):
        source.closed_session_proof(read(HERE / "dated-session-match.json"), datetime.now(UTC))
    elif action != "--deploy":
        local = datetime.now(ZoneInfo("Asia/Shanghai"))
        clock = local.time()
        require(
            local.weekday() < 5
            and any(
                a <= clock < b
                for a, b in [
                    (wall_time(9), wall_time(10, 15)),
                    (wall_time(10, 30), wall_time(11, 30)),
                    (wall_time(13, 30), wall_time(15)),
                    (wall_time(21), wall_time(23)),
                ]
            ),
            "NO_PILOT_OBSERVATION_WINDOW",
        )
    m = read(HERE / "manifest.json")
    require(
        Path.cwd() == Path(m["repository"])
        and m["database_name"] == "fao_maint003_pilot"
        and m["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
        and m["old_pid"] == 61463,
        "PILOT_ONLY",
    )
    if action == "--deploy":
        Path(m["out"]).mkdir(exist_ok=True)
    worker = Deployment(m)
    with create_engine(m["db_url"], hide_parameters=True).connect() as c, coordination(c):
        if action == "--deploy":
            worker.deploy(c, sys.stdin)
        else:
            worker.readiness(c, execute=action.startswith("--resume"), closed=action.endswith("-closed"))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Fixed application gate codes only; never render driver errors or parameters.
        safe = exc.args and isinstance(exc.args[0], str) and re.fullmatch("[A-Z_0-9]+", exc.args[0])
        print(json.dumps({"failed": exc.args[0] if safe else type(exc).__name__}), flush=True)
        sys.exit(1)
