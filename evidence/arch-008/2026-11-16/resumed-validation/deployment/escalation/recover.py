"""One-incident continuation for the Nov 16 interrupted local pilot deployment."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime

from sqlalchemy import create_engine, text
from futures_agent_os.adapters.grok_service_control import CONTROL_LOCK_KEY, clear_stop
from futures_agent_os.decision.producer_fence import lock_account

HERE = Path(__file__).resolve().parent
DEPLOY = HERE.parent


def check(ok, code):
    if not ok:
        raise Gate(code)


class Gate(Exception):
    """Only fixed codes raised by this module are safe to print."""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


check(
    digest(DEPLOY / "controlled_install.py") == "ba76992959078c1e452d77d075fb1ec47048d0aabbcd3682e0c09ed15f7df6a6",
    "PRIOR_HELPER_CHANGED",
)
check(
    digest(DEPLOY / "manifest.json") == "1c984baa262cbb36a4b5331e9c4dcafd58727cf91758ca99f8a9fb9b9bf4a2fa",
    "MANIFEST_CHANGED",
)
spec = importlib.util.spec_from_file_location("arch008_previous_helper", DEPLOY / "controlled_install.py")
previous = importlib.util.module_from_spec(spec)
spec.loader.exec_module(previous)
M = previous.MANIFEST
REQUEST = "arch008-deadline-20261116-pause"
STOP_AT = datetime.fromisoformat("2026-11-16T11:47:40.303356+08:00")
PAUSED_AT = datetime.fromisoformat("2026-11-16T11:47:35.636895+08:00")
check(
    digest(DEPLOY / "economic-before.json") == "4551700ad0e2b9a3d836234c7183f705d21c97f6af5f2e697f775aa9cc1534e1",
    "BASELINE_CHANGED",
)
EXPECTED = json.loads((DEPLOY / "economic-before.json").read_text())["economic_fingerprints"]


def emit(phase, **fields):
    item = json.dumps(dict(at=datetime.now(UTC).isoformat(), phase=phase, **fields), sort_keys=True)
    print(item, flush=True)
    with (HERE / "recovery-execution.jsonl").open("a") as output:
        output.write(item + "\n")


def economics(c):
    return {
        table: dict(
            c.execute(
                text(
                    f"SELECT count(*) n, md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' "
                    f"ORDER BY row_to_json(t)::text),'')) fingerprint FROM {table} t"
                )
            )
            .mappings()
            .one()
        )
        for table in (
            "fao.grok_simulation_account",
            "fao.grok_simulation_order",
            "fao.grok_simulation_fill",
            "fao.grok_simulation_ledger",
            "fao.grok_simulation_lot",
        )
    }


def locked_facts(c, token=None, *, acquire=False):
    account = previous.account_identity(c)
    lock_account(c, account)
    previous.account_identity(c)
    c.execute(text("LOCK TABLE fao.grok_operator_command IN SHARE ROW EXCLUSIVE MODE"))
    exact = c.execute(
        text("""
        SELECT paused AND ctl.request_id=:req AND stop_requested_at=:at AND stop_token IS NOT NULL
           AND stop_ack_token IS NULL AND stop_ack_at IS NULL
           AND EXISTS (SELECT 1 FROM fao.grok_operator_command WHERE request_id=:req
                       AND command='pause' AND status='COMPLETED' AND processed_at=:pause_at)
           AND NOT EXISTS (SELECT 1 FROM fao.grok_operator_command WHERE status='PENDING')
        FROM fao.grok_operator_control ctl WHERE singleton
    """),
        dict(req=REQUEST, at=STOP_AT, pause_at=PAUSED_AT),
    ).scalar_one()
    check(exact, "INCIDENT_IDENTITY_CHANGED")
    check(economics(c) == EXPECTED, "ECONOMIC_FINGERPRINT_CHANGED")
    check(previous.PORT.service_guard(c, "stop")["allowed"], "FLAT_PAUSED_GUARD_REQUIRED")
    if acquire:
        return c.execute(text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton")).scalar_one()
    check(
        token is not None
        and c.execute(
            text("SELECT stop_token=:token FROM fao.grok_operator_control WHERE singleton"), {"token": token}
        ).scalar_one(),
        "INCIDENT_FENCE_CHANGED",
    )


def offline():
    state = previous.CONTROL.status()
    check(not state["loaded"] and not state["running"] and state["pid"] is None, "TARGET_NOT_UNLOADED")
    check(not previous.pid_exists(M["expected_old_pid"]), "OLD_PID_PRESENT")


def install():
    backup = HERE / "product-before"
    backup.mkdir()
    for name, sha in M["product_before"].items():
        if sha:
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(previous.ROOT / name, saved)
            check(digest(saved) == sha, "BACKUP_HASH_CHANGED")
    for name, sha in M["candidate_files"].items():
        target = previous.ROOT / name
        tmp = target.with_name(target.name + ".deadline-install-tmp")
        with tmp.open("xb") as out:
            out.write((previous.CANDIDATE / name).read_bytes())
        check(digest(tmp) == sha, "COPY_HASH_CHANGED")
        os.replace(tmp, target)
    previous.static_identity(True)


def verify():
    tests = [
        "test_arch008_local_provider_deadline",
        "test_arch_002_shadow",
        "test_arch_003_experts",
        "test_arch_008_strategy_data_graph",
        "test_mvp_r_002_capability_probe_contracts",
    ]
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    with (HERE / "installed-targeted.log").open("w") as log:
        result = subprocess.run(
            [
                str(previous.ROOT / ".venv/bin/python"),
                "-c",
                """from pathlib import Path
import sys
src = Path.cwd() / "src"
sys.path.insert(0, str(src))
from futures_agent_os.adapters import codex_app_server
from futures_agent_os.agent_orchestration import arch_experts
for module in (codex_app_server, arch_experts):
    if not Path(module.__file__).resolve().is_relative_to(src.resolve()):
        raise SystemExit("WRONG_TEST_IMPORT_ORIGIN")
    print("verified import", module.__file__, flush=True)
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
""",
                "-o",
                "pythonpath=src",
                *[f"tests/contract/{name}.py" for name in tests],
            ],
            cwd=previous.ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=False,
        )
    check(result.returncode == 0, "INSTALLED_TESTS_FAILED")
    previous.static_identity(True)


def running_pid():
    state = previous.CONTROL.status()
    return state["pid"] if state["running"] else None


def only_launch(pid):
    # Fresh bootstrap creates a new launchd job. Its run counter distinguishes
    # the first process from a crash/relaunch sharing the same append-only log.
    control = previous.CONTROL
    result = control.runner(["launchctl", "print", control.target])
    check(
        result.returncode == 0
        and re.search(r"^\truns = 1$", result.stdout, re.M)
        and re.search(rf"^\tpid = {pid}$", result.stdout, re.M),
        "FIRST_LAUNCH_CHANGED",
    )


def started_at(log, before):
    with log.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        check(
            (stat.st_dev, stat.st_ino) == (before.st_dev, before.st_ino) and stat.st_size >= before.st_size,
            "LOG_CHANGED",
        )
        stream.seek(before.st_size)
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line.endswith(b"\n"):
                return None
            try:
                record = json.loads(line)
            except ValueError, UnicodeError:
                continue
            if isinstance(record, dict) and record.get("main_runtime") == "STARTED":
                check(
                    record.get("scope") == M["scope"] and record.get("instruments") == ["DCE.LH2701", "DCE.I2701"],
                    "WRONG_STARTED_IDENTITY",
                )
                return offset


def run(connection, commands):
    token = None
    log = previous.ROOT / ".runtime/maint004/service.log"
    phases = ["recover", "install", "verify-installed", "start", "clear-stop"]
    new_pid = None
    before = None
    emit("ready", commands=["recover", "install", "verify-installed", "start", "clear-stop", "exit"])
    for raw in commands:
        action = raw.strip()
        if action == "exit":
            return
        check(phases and action == phases[0], "WRONG_PHASE")
        previous.static_identity(action not in ("recover", "install"))
        with previous.transaction(connection):
            if action == "recover":
                offline()
                token = locked_facts(connection, acquire=True)
            else:
                locked_facts(connection, token)
            if action == "install":
                offline()
                install()
            elif action == "verify-installed":
                offline()
            elif action == "start":
                offline()
                check(previous.PORT.service_guard(connection, "start")["allowed"], "START_GUARD_REJECTED")
                before = log.stat()
                previous.CONTROL.start()
            elif action == "clear-stop":
                check(running_pid() == new_pid, "NEW_PID_CHANGED")
                offset = started_at(log, before)
                if offset is None:
                    emit("awaiting-started", pid=new_pid, paused=True, fenced=True)
                    continue
                only_launch(new_pid)
                clear_stop(connection, token)
                check(
                    connection.execute(
                        text("""
                    SELECT paused AND stop_token IS NULL AND stop_requested_at IS NULL
                    AND request_id=:req FROM fao.grok_operator_control WHERE singleton
                """),
                        {"req": REQUEST},
                    ).scalar_one(),
                    "CLEAR_FAILED",
                )
                check(running_pid() == new_pid, "NEW_PID_CHANGED")
        phases.pop(0)
        if action == "verify-installed":
            verify()
        if action == "start":
            deadline = time.monotonic() + 30
            while not (new_pid := running_pid()) and time.monotonic() < deadline:
                time.sleep(0.2)
            check(new_pid and new_pid != M["expected_old_pid"], "NEW_PID_ABSENT")
            only_launch(new_pid)
            emit(action, pid=new_pid, log_offset=before.st_size, paused=True, fenced=True)
        elif action == "clear-stop":
            token = None
            emit(action, pid=new_pid, started_offset=offset, paused=True, fenced=False)
        else:
            emit(action, paused=True, fenced=True)


def main():
    check(Path.cwd() == previous.ROOT and sys.argv[1:] == ["--continue-114740"], "EXPLICIT_INCIDENT_REQUIRED")
    with create_engine(M["db_url"], hide_parameters=True).connect() as connection:
        check(
            connection.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": CONTROL_LOCK_KEY}).scalar_one(),
            "OTHER_CONTROLLER_ACTIVE",
        )
        connection.commit()
        try:
            run(connection, sys.stdin)
        finally:
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CONTROL_LOCK_KEY})
            connection.commit()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Do not render DB errors, exception chains or params (may include a fence token).
        emit("failed", code=exc.args[0] if type(exc) is Gate else type(exc).__name__)
        sys.exit(1)
