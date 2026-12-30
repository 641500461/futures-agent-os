"""Independent recovery guards on real disposable SQL and fake launchd."""

import json
import subprocess
import pytest
from sqlalchemy import text
from test_recovery import setup as setup, r, p, STARTED


def test_loaded_target_is_not_adopted(setup):
    engine, launch, output = setup
    launch.state = "running"
    with engine.connect() as c, pytest.raises(r.Gate, match="TARGET_NOT_UNLOADED"):
        r.run(c, ["recover"])
    assert not (output / "product-before").exists()


def test_changed_original_source_stops_before_fence_adoption(setup):
    engine, launch, output = setup
    path = p.ROOT / "src/futures_agent_os/adapters/codex_app_server.py"
    path.write_text(path.read_text() + "\n# isolated changed bytes\n")
    with engine.connect() as c, pytest.raises(RuntimeError, match="PRODUCT_CHANGED"):
        r.run(c, ["recover"])
    assert not (output / "product-before").exists()


def test_missing_new_started_preserves_phase_and_token_until_real_new_line(setup, monkeypatch):
    engine, launch, output = setup
    monkeypatch.setattr(r, "verify", lambda: None)

    def commands():
        yield from ["recover", "install", "verify-installed", "start"]
        launch.log.write_text(STARTED)  # old prefix only, no new STARTED after boundary
        yield "clear-stop"
        with engine.connect() as c:
            assert c.execute(
                text("SELECT paused AND stop_token IS NOT NULL FROM fao.grok_operator_control")
            ).scalar_one()
        with launch.log.open("a") as out:
            out.write(STARTED)
        yield "clear-stop"

    with engine.connect() as c:
        r.run(c, commands())
    phases = [json.loads(x)["phase"] for x in (output / "recovery-execution.jsonl").read_text().splitlines()]
    assert phases[-2:] == ["awaiting-started", "clear-stop"]
    with engine.connect() as c:
        assert c.execute(text("SELECT paused AND stop_token IS NULL FROM fao.grok_operator_control")).scalar_one()


def test_relaunch_counter_blocks_fence_clear(setup, monkeypatch):
    engine, launch, output = setup
    monkeypatch.setattr(r, "verify", lambda: None)
    original = launch.__class__.__call__

    def changed(self, argv):
        result = original(self, argv)
        if argv[1] == "print" and "bootstrap" in self.calls:
            return subprocess.CompletedProcess(
                result.args, result.returncode, result.stdout.replace("runs = 1", "runs = 2"), result.stderr
            )
        return result

    monkeypatch.setattr(launch.__class__, "__call__", changed)
    with engine.connect() as c, pytest.raises(r.Gate, match="FIRST_LAUNCH_CHANGED"):
        r.run(c, ["recover", "install", "verify-installed", "start", "clear-stop"])
    with engine.connect() as c:
        assert c.execute(text("SELECT paused AND stop_token IS NOT NULL FROM fao.grok_operator_control")).scalar_one()
