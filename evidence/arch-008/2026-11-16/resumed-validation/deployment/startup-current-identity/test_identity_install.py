"""Full two interrupted launches and the reviewed identity correction on disposable SQL."""

import importlib.util
import json
from pathlib import Path
import shutil
import sys

import pytest
from sqlalchemy import text

HERE = Path(__file__).resolve().parent
fixture_spec = importlib.util.spec_from_file_location(
    "arch008_previous_rehearsal", HERE.parent / "escalation/test_recovery.py"
)
old_fixture = importlib.util.module_from_spec(fixture_spec)
fixture_spec.loader.exec_module(old_fixture)
setup = old_fixture.setup

spec = importlib.util.spec_from_file_location("arch008_identity_install", HERE / "install_identity.py")
i = importlib.util.module_from_spec(spec)
spec.loader.exec_module(i)


def load_startup(path):
    spec = importlib.util.spec_from_file_location("futures_agent_os.adapters.rehearsed_startup", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def partial(setup, monkeypatch):
    eng, launch, old_output = setup
    r = old_fixture.r
    p = old_fixture.p
    output = old_output.parent / "run" / "current"
    output.mkdir(parents=True)
    for f in ("before", "candidate"):
        shutil.copytree(HERE / f, output / f)
    for f in ("verify_identity.py", "source-current.json"):
        shutil.copy2(HERE / f, output / f)
    for name in i.M["files"]:
        original = HERE / "before" / ("rules-v1.json" if name.endswith("rules.json") else Path(name).name)
        target = p.ROOT / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, target)
    # The first continuation exercises the complete original four-file install
    # and validation in the principal reproduction test.
    rows = {
        item["row"]["instrument_id"]: item["row"] for item in json.loads((HERE / "source-current.json").read_text())
    }
    startup_path = p.ROOT / "src/futures_agent_os/adapters/pilot_startup_registry.py"
    runtime = p.ROOT / ".runtime/maint003"

    def first_attempt():
        yield from ["recover", "install", "verify-installed", "start"]
        with pytest.raises(ValueError, match="expiry differs"):
            load_startup(startup_path).pilot_startup_registry(runtime, read_identity=rows.__getitem__)
        launch.state = "exited"
        launch.log.write_text(old_fixture.STARTED)
        yield "clear-stop"

    with eng.connect() as c, pytest.raises(r.Gate, match="NEW_PID_CHANGED"):
        r.run(c, first_attempt())
    # Stop failed KeepAlive job under same full identity and canonical guards.
    with eng.connect() as c, p.transaction(c):
        r.locked_facts(c, acquire=True)
        assert p.PORT.service_guard(c, "stop")["allowed"]
        p.CONTROL.stop()
        assert not p.CONTROL.status()["loaded"]
    assert old_fixture.STARTED == launch.log.read_text()
    pre = output.parent / "escalation"
    pre.mkdir()
    shutil.copy2(old_output / "recovery-execution.jsonl", pre / "recovery-execution.jsonl")
    (output / "failure-stop.json").write_text(json.dumps({"unloaded": True, "fixture": True}))
    m = {
        **i.M,
        "failed_start_pid": 31666,
        "prior_execution": i.digest(pre / "recovery-execution.jsonl"),
        "failure_stop": i.digest(output / "failure-stop.json"),
    }
    for attr, value in (("r", r), ("p", p), ("HERE", output), ("M", m)):
        monkeypatch.setattr(i, attr, value)
    yield eng, launch, output, rows, startup_path, runtime


def test_two_failures_then_corrected_start_and_clear(partial, monkeypatch):
    eng, launch, output, rows, startup_path, runtime = partial
    # Make the second bootstrap produce a distinct PID. Its STARTED is emitted
    # only after the actual installed static catalog + rule resolver can run.
    old_call = type(launch).__call__

    def run_launch(this, argv):
        if argv[1] == "bootstrap":
            load_startup(startup_path).pilot_startup_registry(runtime, read_identity=rows.__getitem__)
            result = old_call(this, argv)
            this.pid = 31667
            return result
        return old_call(this, argv)

    monkeypatch.setattr(type(launch), "__call__", run_launch)
    monkeypatch.setattr(sys, "argv", ["install_identity.py", "--continue-after-53414"])

    def cmds():
        yield from ["recover", "install", "verify-installed", "start", "clear-stop", "exit"]

    monkeypatch.setattr(sys, "stdin", cmds())
    i.main()
    events = [json.loads(x) for x in (output / "identity-execution.jsonl").read_text().splitlines()]
    assert [x["phase"] for x in events] == ["ready", "recover", "install", "verify-installed", "start", "clear-stop"]
    assert events[-1]["pid"] == 31667 and not events[-1]["fenced"] and events[-1]["paused"]
    assert (output / "product-before/rules.json").read_bytes() == (HERE / "before/rules-v1.json").read_bytes()
    with eng.connect() as c:
        assert c.execute(
            text("SELECT paused AND stop_token IS NULL AND stop_ack_token IS NULL FROM fao.grok_operator_control")
        ).scalar_one()
        assert old_fixture.r.economics(c) == old_fixture.r.EXPECTED
    assert '"original_release_replay": true' in (output / "installed-targeted.log").read_text()
