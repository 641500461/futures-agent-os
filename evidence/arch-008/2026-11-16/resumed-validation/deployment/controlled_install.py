"""Reviewed pilot-only installer. Preparation does not execute this module.

Execution is a single persistent stdin-driven session so the own stop token stays
only in memory. No unknown fence recovery is provided. Any exception exits while
leaving pause/fence intact; do not restart this helper to clear a prior fence.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
from uuid import UUID

from sqlalchemy import create_engine, text

from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_service_control import (
    CONTROL_LOCK_KEY,
    LaunchdServiceControl,
    clear_stop,
    request_stop,
)
from futures_agent_os.decision.producer_fence import lock_account

DIRECTORY = Path(__file__).resolve().parent
MANIFEST = json.loads((DIRECTORY / "manifest.json").read_text())
ROOT = Path(MANIFEST["repository"])
CANDIDATE = Path(MANIFEST["candidate"])
PORT = OperatorPort()
PROCESSOR = OperatorProcessor()
CONTROL = LaunchdServiceControl(label=MANIFEST["label"], plist=Path(MANIFEST["plist"]))


def require(value, code):
    if not value:
        raise RuntimeError(code)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def emit(phase, **data):
    item = {"at": datetime.now(UTC).isoformat(), "phase": phase, **data}
    line = json.dumps(item, default=str, sort_keys=True)
    print(line, flush=True)
    with (DIRECTORY / "execution.jsonl").open("a") as output:
        output.write(line + "\n")


def static_identity(installed=False):
    require(sha(CONTROL.plist) == MANIFEST["plist_sha256"], "PLIST_CHANGED")
    plist = plistlib.loads(CONTROL.plist.read_bytes())
    require(plist["Label"] == MANIFEST["label"], "WRONG_TARGET")
    require(plist["ProgramArguments"] == MANIFEST["program_arguments"], "ARGUMENTS_CHANGED")
    for relative, expected in MANIFEST["unchanged_files"].items():
        require(sha(ROOT / relative) == expected, "INSTALLED_IDENTITY_CHANGED")
    pilot = (ROOT / "scripts/run_live_event_pilot.py").read_text()
    require(f'create_engine("{MANIFEST["db_url"]}")' in pilot, "PILOT_DATABASE_BINDING_CHANGED")
    profiles = 0
    for name in ("experts.json", "full.json"):
        registry = json.loads((ROOT / ".runtime/maint004" / name).read_text())
        profiles += len(registry["profiles"])
    require(profiles == 14, "ROLE_COUNT_CHANGED")
    for relative, expected in MANIFEST["candidate_files"].items():
        require(sha(CANDIDATE / relative) == expected, "CANDIDATE_CHANGED")
        actual = ROOT / relative
        expected_product = expected if installed else MANIFEST["product_before"][relative]
        require((sha(actual) if actual.exists() else None) == expected_product, "PRODUCT_CHANGED")


@contextmanager
def transaction(connection):
    with connection.begin():
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(text("SET LOCAL lock_timeout='5s'"))
        yield connection


def account_identity(connection):
    account = connection.execute(
        text("SELECT account_id FROM fao.grok_simulation_account WHERE singleton")
    ).scalar_one()
    require(account == UUID(MANIFEST["account_id"]), "WRONG_ACCOUNT")
    producer = (
        connection.execute(
            text("""SELECT generation,state,producer_id,config_version
        FROM fao.arch_producer_binding WHERE account_id=:id AND decision_scope=:scope"""),
            {"id": account, "scope": MANIFEST["scope"]},
        )
        .mappings()
        .one()
    )
    require(
        producer["generation"] == MANIFEST["generation"]
        and producer["state"] == "ACTIVE"
        and producer["producer_id"] == "internal-main"
        and producer["config_version"] == MANIFEST["config_version"],
        "PRODUCER_CHANGED",
    )
    return account


def economics(connection):
    return {
        name: connection.execute(text(f"SELECT count(*) FROM fao.grok_simulation_{name}")).scalar_one()
        for name in ("lot", "order", "fill", "ledger")
    }


def canonical(connection, command):
    request = "arch008-deadline-20261116-" + command
    with transaction(connection):
        # Refuse to drain any other command; table lock excludes concurrent enqueue.
        connection.execute(text("LOCK TABLE fao.grok_operator_command IN SHARE ROW EXCLUSIVE MODE"))
        pending = (
            connection.execute(text("SELECT request_id FROM fao.grok_operator_command WHERE status='PENDING'"))
            .scalars()
            .all()
        )
        require(not pending or pending == [request], "UNRELATED_PENDING_COMMAND")
        # Public command creation retains its restricted enqueue identity.
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        PORT.submit(connection, command, request, {}, datetime.now(UTC))
        # Domain service consumption/locking uses the existing business owner;
        # runtime intentionally has no UPDATE privilege on command/task rows.
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        pending = (
            connection.execute(text("SELECT request_id FROM fao.grok_operator_command WHERE status='PENDING'"))
            .scalars()
            .all()
        )
        require(not pending or pending == [request], "UNRELATED_PENDING_COMMAND")
        if pending:
            require(PROCESSOR.process_pending(connection, limit=1) == 1, "EXACT_COMMAND_NOT_PROCESSED")
        status = connection.execute(
            text("SELECT status FROM fao.grok_operator_command WHERE request_id=:id"), {"id": request}
        ).scalar_one()
        require(status == "COMPLETED", "CANONICAL_COMMAND_FAILED")
    emit(command, request_id=request, status=status)


def pid_exists(pid):
    return (
        subprocess.run(["ps", "-p", str(pid), "-o", "pid="], capture_output=True, text=True, check=False).returncode
        == 0
    )


def main():
    require(Path.cwd() == ROOT, "WRONG_WORKING_DIRECTORY")
    require(sys.argv[1:] == ["--execute-reviewed-phases"], "EXPLICIT_EXECUTION_FLAG_REQUIRED")
    engine = create_engine(MANIFEST["db_url"], pool_pre_ping=True)
    own_token = None
    installed = False
    new_pid = None
    start_log_offset = None
    start_log_identity = None
    baseline = None
    stage = "new"
    with engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": CONTROL_LOCK_KEY})
        connection.commit()
        try:
            emit(
                "ready",
                commands=["preflight", "pause", "stop-install", "verify-installed", "start", "clear-stop", "exit"],
                resume="ROOT must separately prove fresh exact current sources before canonical resume",
            )
            for raw in sys.stdin:
                action = raw.strip()
                if action == "exit":
                    break
                static_identity(installed)
                if action == "preflight":
                    require(stage == "new", "WRONG_STAGE")
                    state = CONTROL.status()
                    require(state["running"] and state["pid"] == MANIFEST["expected_old_pid"], "OLD_SERVICE_CHANGED")
                    with transaction(connection):
                        account_identity(connection)
                        require(
                            not connection.execute(
                                text("SELECT stop_token IS NOT NULL FROM fao.grok_operator_control WHERE singleton")
                            ).scalar_one(),
                            "UNKNOWN_EXISTING_FENCE",
                        )
                        baseline = economics(connection)
                        require(baseline["lot"] == 0 and baseline["fill"] == 12, "ECONOMIC_BASELINE_CHANGED")
                    stage = "preflight"
                    emit(action, launchd=state, economics=baseline, is_fenced=False)
                elif action == "pause":
                    require(stage == "preflight", "WRONG_STAGE")
                    canonical(connection, "pause")
                    with transaction(connection):
                        guard = PORT.service_guard(connection, "stop")
                        require(guard["allowed"], "FLAT_STOP_GUARD_REJECTED")
                    stage = "paused"
                    emit("pause-guard", guard=guard)
                elif action == "stop-install":
                    require(stage == "paused", "WRONG_STAGE")
                    require(CONTROL.status()["pid"] == MANIFEST["expected_old_pid"], "OLD_SERVICE_CHANGED")
                    with transaction(connection):
                        account_identity(connection)
                        require(
                            not connection.execute(
                                text(
                                    "SELECT stop_token IS NOT NULL FROM fao.grok_operator_control WHERE singleton FOR UPDATE"
                                )
                            ).scalar_one(),
                            "UNKNOWN_EXISTING_FENCE",
                        )
                        guard, own_token = request_stop(connection)
                        require(own_token is not None and guard["allowed"], "STOP_FENCE_REJECTED")
                    emit("stop-fence-committed", is_fenced=True, acknowledged=False)
                    with transaction(connection):
                        lock_account(connection, UUID(MANIFEST["account_id"]))
                        require(
                            connection.execute(
                                text(
                                    "SELECT paused AND stop_token=:token FROM fao.grok_operator_control WHERE singleton"
                                ),
                                {"token": own_token},
                            ).scalar_one(),
                            "OWN_FENCE_CHANGED",
                        )
                        guard = PORT.service_guard(connection, "stop")
                        require(guard["allowed"], "FINAL_FLAT_STOP_GUARD_REJECTED")
                        stopped = CONTROL.stop()
                        require(not stopped["after"]["loaded"], "SERVICE_NOT_UNLOADED")
                        deadline = time.monotonic() + 10
                        while pid_exists(MANIFEST["expected_old_pid"]) and time.monotonic() < deadline:
                            time.sleep(0.1)
                        require(not pid_exists(MANIFEST["expected_old_pid"]), "OLD_PID_STILL_EXISTS")
                        require(economics(connection) == baseline, "ECONOMICS_CHANGED")
                    emit("stopped", launchd=stopped, old_pid_exited=True, guard=guard, is_fenced=True)
                    backup = DIRECTORY / "product-before"
                    for relative in MANIFEST["candidate_files"]:
                        original = ROOT / relative
                        if original.exists():
                            saved = backup / relative
                            saved.parent.mkdir(parents=True, exist_ok=True)
                            require(not saved.exists(), "BACKUP_ALREADY_EXISTS")
                            shutil.copy2(original, saved)
                    for relative, expected in MANIFEST["candidate_files"].items():
                        target = ROOT / relative
                        temp = target.with_name(target.name + ".deadline-install-tmp")
                        require(not temp.exists(), "INSTALL_TEMP_ALREADY_EXISTS")
                        temp.write_bytes((CANDIDATE / relative).read_bytes())
                        require(sha(temp) == expected, "INSTALL_COPY_HASH_FAILED")
                        os.replace(temp, target)
                    installed = True
                    static_identity(True)
                    stage = "installed"
                    emit("installed", hashes=MANIFEST["candidate_files"], is_fenced=True)
                elif action == "verify-installed":
                    require(stage == "installed", "WRONG_STAGE")
                    environment = dict(os.environ)
                    environment.pop("PYTHONPATH", None)
                    tests = [
                        "test_arch008_local_provider_deadline.py",
                        "test_arch_002_shadow.py",
                        "test_arch_003_experts.py",
                        "test_arch_008_strategy_data_graph.py",
                        "test_mvp_r_002_capability_probe_contracts.py",
                    ]
                    result = subprocess.run(
                        [
                            str(ROOT / ".venv/bin/python"),
                            "-m",
                            "pytest",
                            *[str(ROOT / "tests/contract" / item) for item in tests],
                        ],
                        cwd=ROOT,
                        env=environment,
                        capture_output=True,
                        text=True,
                        check=False,
                        timeout=90,
                    )
                    (DIRECTORY / "installed-targeted.log").write_text(result.stdout + result.stderr)
                    require(result.returncode == 0, "INSTALLED_TESTS_FAILED")
                    static_identity(True)
                    stage = "verified"
                    emit(action, tests_exit_code=0, profile_registry_files_unchanged=True, role_count=14)
                elif action == "start":
                    require(stage == "verified", "WRONG_STAGE")
                    with transaction(connection):
                        account_identity(connection)
                        guard = PORT.service_guard(connection, "start")
                        require(guard["facts"]["paused"] and guard["allowed"], "START_REQUIRES_PAUSED")
                    log = ROOT / ".runtime/maint004/service.log"
                    stat = log.stat()
                    start_log_offset = stat.st_size
                    start_log_identity = (stat.st_dev, stat.st_ino)
                    state = CONTROL.start()
                    new_pid = state["after"]["pid"]
                    require(
                        new_pid and new_pid != MANIFEST["expected_old_pid"] and state["after"]["running"],
                        "START_UNVERIFIED",
                    )
                    stage = "started"
                    emit(action, launchd=state, is_fenced=True, paused=True)
                elif action == "clear-stop":
                    require(stage == "started" and own_token is not None, "WRONG_STAGE_OR_NO_OWN_TOKEN")
                    require(CONTROL.status()["pid"] == new_pid, "NEW_PID_CHANGED")
                    # ROOT supplies the newly observed STARTED line as a bounded file offset.
                    emit(
                        "clear-stop-awaiting-started-offset",
                        note="send STARTED:<byte offset> from this new process only",
                    )
                    offset_line = next(sys.stdin).strip()
                    require(offset_line.startswith("STARTED:"), "STARTED_OFFSET_REQUIRED")
                    offset = int(offset_line.split(":", 1)[1])
                    require(start_log_offset is not None and offset >= start_log_offset, "OLD_STARTUP_LINE_REJECTED")
                    log = ROOT / ".runtime/maint004/service.log"
                    with log.open("rb") as stream:
                        stat = os.fstat(stream.fileno())
                        require((stat.st_dev, stat.st_ino) == start_log_identity, "STARTUP_LOG_ROTATED")
                        require(stat.st_size > offset, "STARTUP_LINE_ABSENT")
                        stream.seek(offset)
                        line = stream.readline()
                        require(line.endswith(b"\n"), "STARTUP_LINE_INCOMPLETE")
                        entry = json.loads(line)
                    require(
                        entry.get("main_runtime") == "STARTED"
                        and entry.get("scope") == MANIFEST["scope"]
                        and entry.get("instruments") == ["DCE.LH2701", "DCE.I2701"],
                        "NEW_STARTUP_UNVERIFIED",
                    )
                    with transaction(connection):
                        lock_account(connection, UUID(MANIFEST["account_id"]))
                        require(
                            connection.execute(
                                text(
                                    "SELECT paused AND stop_token=:token FROM fao.grok_operator_control WHERE singleton"
                                ),
                                {"token": own_token},
                            ).scalar_one(),
                            "OWN_FENCE_CHANGED",
                        )
                        require(PORT.service_guard(connection, "stop")["allowed"], "CLEAR_REQUIRES_FLAT_PAUSED")
                        clear_stop(connection, own_token)
                        require(
                            not connection.execute(
                                text("SELECT stop_token IS NOT NULL FROM fao.grok_operator_control WHERE singleton")
                            ).scalar_one(),
                            "CLEAR_FAILED",
                        )
                    own_token = None
                    stage = "cleared-paused"
                    emit(action, is_fenced=False, paused=True, resume="NOT_PERFORMED")
                else:
                    raise RuntimeError("UNKNOWN_PHASE")
        finally:
            # Unlock only coordination; pause/fence never implicitly cleared.
            connection.rollback()
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": CONTROL_LOCK_KEY})
            connection.commit()
    engine.dispose()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # SQL driver exceptions can embed bound secret tokens; never render them.
        emit("failed", error_type=type(error).__name__, state="STOP_AND_INSPECT_PAUSE_FENCE")
        sys.exit(1)
