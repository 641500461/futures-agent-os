"""Real isolated SQL plus real installer filesystem/tests and simulated launchd."""

import importlib.util
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from futures_agent_os.adapters.grok_service_control import LaunchdServiceControl

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("arch008_recover", HERE / "recover.py")
r = importlib.util.module_from_spec(spec)
spec.loader.exec_module(r)
p = r.previous
REAL_ROOT = p.ROOT
URL = os.environ["ARCH008_DEPLOYMENT_TEST_DB_URL"]
parsed = make_url(URL)
assert (
    parsed.database.startswith("fao_arch004_shadow_")
    and parsed.username == "qiu"
    and parsed.query.get("host") == "/tmp"
)
STARTED = (
    json.dumps({"main_runtime": "STARTED", "scope": r.M["scope"], "instruments": ["DCE.LH2701", "DCE.I2701"]}) + "\n"
)


class Launch:
    def __init__(self, log):
        self.state = "running"
        self.pid = r.M["expected_old_pid"]
        self.log = log
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv[1])
        if argv[1] == "bootout":
            self.state = "terminating"
        elif argv[1] == "bootstrap":
            assert self.state == "off"
            self.state = "starting"
            self.pid = 31666
        elif argv[1] == "print":
            if self.state == "off":
                return subprocess.CompletedProcess(argv, 113, "", "")
            state = self.state
            if state == "terminating":
                self.state = "off"
            if state == "starting":
                self.state = "running"
                with self.log.open("a") as out:
                    out.write(STARTED)
            return subprocess.CompletedProcess(argv, 0, f"\tstate = {state}\n\tpid = {self.pid}\n\truns = 1\n", "")
        else:
            raise AssertionError("UNEXPECTED_LAUNCH_COMMAND")
        return subprocess.CompletedProcess(argv, 0, "", "")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    output = tmp_path / "evidence"
    output.mkdir()
    root.mkdir()
    m = dict(r.M)
    for folder in ("src", "tests", "scripts"):
        shutil.copytree(p.CANDIDATE / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__"))
    for folder in ("prompts", "schemas", "docs", "examples", "datasets", "evidence", "migrations"):
        (root / folder).symlink_to(p.CANDIDATE / folder)
    shutil.copy2(p.CANDIDATE / "pyproject.toml", root / "pyproject.toml")
    (root / ".venv").symlink_to(REAL_ROOT / ".venv")
    for name, expected in m["product_before"].items():
        target = root / name
        if expected is None:
            target.unlink()
        else:
            source = REAL_ROOT / name
            if r.digest(source) != expected:
                source = HERE / "product-before" / name
            assert r.digest(source) == expected
            shutil.copy2(source, target)
    for name in m["unchanged_files"]:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REAL_ROOT / name, target)
    script = root / "scripts/run_live_event_pilot.py"
    script.write_text(script.read_text().replace(m["db_url"], URL))
    m["unchanged_files"] = {**m["unchanged_files"], "scripts/run_live_event_pilot.py": r.digest(script)}
    m["db_url"] = URL
    log = root / ".runtime/maint004/service.log"
    log.write_text(STARTED)
    launch = Launch(log)
    plist = tmp_path / "fixture.plist"
    plist.write_bytes(plistlib.dumps({"Label": "isolated.test", "ProgramArguments": ["isolated"]}))
    m.update(label="isolated.test", plist_sha256=r.digest(plist), program_arguments=["isolated"])
    for mod, attr, value in (
        (r, "HERE", output),
        (r, "M", m),
        (p, "MANIFEST", m),
        (p, "ROOT", root),
        (p, "DIRECTORY", output),
        (p, "CONTROL", LaunchdServiceControl("isolated.test", plist, launch)),
        (
            p,
            "pid_exists",
            lambda pid: (
                launch.state not in ("off", "starting", "running") or (launch.pid == pid and launch.state == "running")
            ),
        ),
    ):
        monkeypatch.setattr(mod, attr, value)
    monkeypatch.chdir(root)
    engine = create_engine(URL, hide_parameters=True)
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(
            text(
                "TRUNCATE fao.grok_operator_control,fao.grok_operator_command,fao.grok_simulation_account,fao.grok_simulation_market_event,fao.arch_producer_binding CASCADE"
            )
        )
        for sql in (HERE / "fixture.sql").read_text().split(";"):
            if sql.strip():
                c.execute(text(sql))
        monkeypatch.setattr(r, "EXPECTED", r.economics(c))
    monkeypatch.setattr(sys, "stdin", io.StringIO("preflight\npause\nstop-install\n"))
    monkeypatch.setattr(sys, "argv", ["old.py", "--execute-reviewed-phases"])
    with pytest.raises(RuntimeError, match="^SERVICE_NOT_UNLOADED$"):
        p.main()
    phases = [json.loads(line)["phase"] for line in (output / "execution.jsonl").read_text().splitlines()]
    assert phases == ["ready", "preflight", "pause", "pause-guard", "stop-fence-committed"]
    assert launch.state == "off" and launch.calls.count("bootout") == 1
    with engine.begin() as c:
        row = c.execute(
            text("SELECT stop_requested_at, paused,stop_ack_token IS NULL FROM fao.grok_operator_control")
        ).one()
        assert row[1:] == (True, True)
        monkeypatch.setattr(r, "STOP_AT", row[0])
        monkeypatch.setattr(
            r, "PAUSED_AT", c.execute(text("SELECT processed_at FROM fao.grok_operator_command")).scalar_one()
        )
    yield engine, launch, output
    engine.dispose()


def test_full_incident_recovery_all_phases(setup, monkeypatch):
    engine, launch, output = setup
    monkeypatch.setattr(sys, "argv", ["recover.py", "--continue-114740"])

    def commands():
        yield from ("recover", "install", "verify-installed", "start")
        # Only the historical STARTED remains; the first clear must retain pause
        # and the fence. A fresh line after bootstrap enables the second attempt.
        launch.log.write_text(STARTED)
        yield "clear-stop"
        with engine.connect() as c:
            assert c.execute(
                text("SELECT paused AND stop_token IS NOT NULL FROM fao.grok_operator_control")
            ).scalar_one()
        with launch.log.open("a") as output_log:
            output_log.write(STARTED)
        yield from ("clear-stop", "exit")

    monkeypatch.setattr(sys, "stdin", commands())
    r.main()
    journal = [json.loads(x) for x in (output / "recovery-execution.jsonl").read_text().splitlines()]
    assert [v["phase"] for v in journal] == [
        "ready",
        "recover",
        "install",
        "verify-installed",
        "start",
        "awaiting-started",
        "clear-stop",
    ]
    assert journal[-1]["started_offset"] == len(STARTED.encode())
    transcript = (output / "installed-targeted.log").read_text()
    assert "120 passed" in transcript
    for module in ("adapters/codex_app_server.py", "agent_orchestration/arch_experts.py"):
        assert f"verified import {p.ROOT}/src/futures_agent_os/{module}" in transcript
    assert launch.calls.count("bootstrap") == 1
    with engine.begin() as c:
        assert c.execute(
            text("SELECT paused AND stop_token IS NULL AND stop_ack_token IS NULL FROM fao.grok_operator_control")
        ).scalar_one()
        assert r.economics(c) == r.EXPECTED


@pytest.mark.parametrize(
    "change,code",
    [
        ("UPDATE fao.grok_operator_control SET stop_requested_at=now()", "INCIDENT_IDENTITY_CHANGED"),
        ("UPDATE fao.grok_operator_control SET request_id='different'", "INCIDENT_IDENTITY_CHANGED"),
        (
            "UPDATE fao.grok_operator_control SET stop_ack_token=stop_token,stop_ack_at=now()",
            "INCIDENT_IDENTITY_CHANGED",
        ),
        ("UPDATE fao.grok_simulation_account SET cash=cash+1", "ECONOMIC_FINGERPRINT_CHANGED"),
        ("UPDATE fao.arch_producer_binding SET generation=6", "PRODUCER_CHANGED"),
    ],
)
def test_changed_incident_not_adopted(setup, change, code):
    engine, launch, _ = setup
    with engine.begin() as c:
        c.execute(text(change))
    with engine.connect() as c, pytest.raises((r.Gate, RuntimeError), match=code):
        r.run(c, ["recover"])
    assert "bootstrap" not in launch.calls
    with engine.connect() as c:
        assert c.execute(text("SELECT paused AND stop_token IS NOT NULL FROM fao.grok_operator_control")).scalar_one()


def test_changed_token_between_phases_does_not_install(setup):
    engine, _, output = setup

    def commands():
        yield "recover"
        with engine.begin() as c:
            c.execute(text("UPDATE fao.grok_operator_control SET stop_token=gen_random_uuid()"))
        yield "install"

    with engine.connect() as c, pytest.raises(r.Gate, match="INCIDENT_FENCE_CHANGED"):
        r.run(c, commands())
    assert not (output / "product-before").exists()
