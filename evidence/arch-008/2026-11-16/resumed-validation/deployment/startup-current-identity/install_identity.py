"""Continue the precise post-install, pre-STARTED incident while the pilot is offline."""

from datetime import UTC, datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from sqlalchemy import create_engine, text
from futures_agent_os.adapters.grok_service_control import CONTROL_LOCK_KEY, clear_stop

HERE = Path(__file__).resolve().parent
M = json.loads((HERE / "installation.json").read_text())
prior = HERE.parent / "escalation/recover.py"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


if digest(prior) != M["previous_recovery"]:
    raise SystemExit("PRIOR_CONTROLLER_CHANGED")
spec = importlib.util.spec_from_file_location("prior_incident_controller", prior)
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
p = r.previous
check = r.check


def record(stage, **facts):
    line = json.dumps({"phase": stage, "at": datetime.now(UTC).isoformat(), **facts})
    print(line, flush=True)
    with (HERE / "identity-execution.jsonl").open("a") as stream:
        stream.write(line + "\n")


def identity(installed):
    p.static_identity(True)
    check(
        digest(HERE.parent / "escalation/recovery-execution.jsonl") == M["prior_execution"]
        and digest(HERE / "failure-stop.json") == M["failure_stop"],
        "WRONG_PRIOR_INCIDENT",
    )
    check(
        digest(HERE / "verify_identity.py") == M["verify_file"]
        and digest(HERE / "before/rules-v1.json") == M["previous_release"]
        and digest(HERE / "source-current.json") == M["catalog"],
        "WRONG_RULE_EVIDENCE",
    )
    for name, hashes in M["files"].items():
        check(digest(p.ROOT / name) == hashes["candidate" if installed else "before"], "PRODUCT_BYTES_CHANGED")
        check(digest(HERE / "candidate" / Path(name).name) == hashes["candidate"], "CANDIDATE_BYTES_CHANGED")


def offline():
    r.offline()
    check(not p.pid_exists(M["failed_start_pid"]), "FAILED_START_PID_PRESENT")


def install():
    backup = HERE / "product-before"
    backup.mkdir()
    for name, hashes in M["files"].items():
        src = p.ROOT / name
        dst = backup / src.name
        shutil.copy2(src, dst)
        check(digest(dst) == hashes["before"], "BACKUP_FAILED")
    staged = []
    for name, hashes in M["files"].items():
        target = p.ROOT / name
        temp = target.with_name(target.name + ".identity-install-tmp")
        with temp.open("xb") as output:
            output.write((HERE / "candidate" / target.name).read_bytes())
        check(digest(temp) == hashes["candidate"], "STAGING_FAILED")
        staged.append((temp, target))
    for temp, target in staged:
        os.replace(temp, target)
    identity(True)


def verify():
    code = """from pathlib import Path
import sys,runpy,json
root=Path.cwd()
sys.path.insert(0,str(root/'src'))
from futures_agent_os.adapters import pilot_startup_registry as startup
if Path(startup.__file__).resolve()!=root/'src/futures_agent_os/adapters/pilot_startup_registry.py':
    raise SystemExit("WRONG_IMPORT")
print("installed startup",startup.__file__,flush=True)
evidence=Path(sys.argv.pop(1))
verify=runpy.run_path(str(evidence/'verify_identity.py'))['verify']
print(json.dumps(verify(root/'.runtime/maint003',evidence)),flush=True)
import pytest
raise SystemExit(pytest.main(sys.argv[1:]))
"""
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    files = [
        "test_arch008_pilot_startup_registry",
        "test_local_008_tqsdk_rule_release",
        "test_maint003_ram_snapshot",
        "test_arch008_local_provider_deadline",
        "test_arch_002_shadow",
        "test_arch_003_experts",
        "test_arch_008_strategy_data_graph",
        "test_mvp_r_002_capability_probe_contracts",
    ]
    with (HERE / "installed-targeted.log").open("w") as log:
        result = subprocess.run(
            [
                str(p.ROOT / ".venv/bin/python"),
                "-c",
                code,
                str(HERE),
                "-o",
                "pythonpath=src",
                *[f"tests/contract/{f}.py" for f in files],
            ],
            cwd=p.ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=150,
            check=False,
        )
    check(result.returncode == 0, "INSTALLED_IDENTITY_OR_TESTS_FAILED")


def run(c, commands):
    actions = ["recover", "install", "verify-installed", "start", "clear-stop"]
    token = None
    new_pid = None
    log = p.ROOT / ".runtime/maint004/service.log"
    before = None
    record("ready", commands=actions + ["exit"])
    for raw in commands:
        action = raw.strip()
        if action == "exit":
            break
        check(actions and action == actions[0], "WRONG_PHASE")
        identity(action not in ("recover", "install"))
        with p.transaction(c):
            if action == "recover":
                offline()
                token = r.locked_facts(c, acquire=True)
            else:
                r.locked_facts(c, token)
            if action == "install":
                offline()
                install()
            elif action == "verify-installed":
                offline()
            elif action == "start":
                offline()
                check(p.PORT.service_guard(c, "start")["allowed"], "START_GUARD_REJECTED")
                before = log.stat()
                p.CONTROL.start()
            elif action == "clear-stop":
                check(r.running_pid() == new_pid, "NEW_PID_CHANGED")
                offset = r.started_at(log, before)
                if offset is None:
                    record("awaiting-started", paused=True, fenced=True, pid=new_pid)
                    continue
                r.only_launch(new_pid)
                clear_stop(c, token)
                check(
                    c.execute(
                        text("""SELECT paused AND stop_token IS NULL AND stop_requested_at IS NULL AND
                        request_id=:req FROM fao.grok_operator_control WHERE singleton"""),
                        {"req": r.REQUEST},
                    ).scalar_one(),
                    "CLEAR_FAILED",
                )
                check(r.running_pid() == new_pid, "NEW_PID_CHANGED")
        actions.pop(0)
        if action == "verify-installed":
            verify()
            identity(True)
        if action == "start":
            end = time.monotonic() + 30
            while not (new_pid := r.running_pid()) and time.monotonic() < end:
                time.sleep(0.2)
            check(new_pid and new_pid not in (M["failed_start_pid"], p.MANIFEST["expected_old_pid"]), "NEW_PID_ABSENT")
            r.only_launch(new_pid)
            record(action, paused=True, fenced=True, pid=new_pid, log_offset=before.st_size)
        elif action == "clear-stop":
            token = None
            record(action, paused=True, fenced=False, pid=new_pid, started_offset=offset)
        else:
            record(action, paused=True, fenced=True)


def main():
    check(Path.cwd() == p.ROOT and sys.argv[1:] == ["--continue-after-53414"], "EXPLICIT_INCIDENT_REQUIRED")
    with create_engine(p.MANIFEST["db_url"], hide_parameters=True).connect() as c:
        check(
            c.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": CONTROL_LOCK_KEY}).scalar_one(),
            "OTHER_CONTROLLER_ACTIVE",
        )
        c.commit()
        try:
            run(c, sys.stdin)
        finally:
            c.rollback()
            c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CONTROL_LOCK_KEY})
            c.commit()


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        record("failed", code=err.args[0] if type(err) is r.Gate else type(err).__name__)
        sys.exit(1)
