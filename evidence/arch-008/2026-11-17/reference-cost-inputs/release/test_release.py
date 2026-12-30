"""Real isolated PostgreSQL control/reference state; fake launchd, no provider/order calls."""

from datetime import UTC, datetime, timedelta
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[4]
LEGACY = HERE.parents[2] / "2026-11-16/resumed-validation/strategy-phase"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


install = load(HERE / "controller.py", "reference_cost_release")
oldinstall = load(LEGACY / "resume-current-sources/controller.py", "prior_pair_release")
# Historical fixture imports its controller by bare module name.
sys.modules["controller"] = oldinstall
sys.path.insert(0, str(LEGACY / "resume-current-sources"))
oldtests = load(LEGACY / "resume-current-sources/test_resume.py", "prior_pair_fixture_tests")

URL = os.environ["RAM_PAIR_TEST_DB"]
assert make_url(URL).database.startswith("fao_arch004_shadow_pair_")


@pytest.fixture
def state(tmp_path, monkeypatch):
    # Each case starts at0036; only this isolated fixture database is downgraded.
    subprocess.run(
        [str(ROOT / ".venv/bin/alembic"), "downgrade", "0036_arch_008_research_refresh"],
        env=dict(os.environ, FAO_DATABASE_URL=URL),
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    prior = oldtests.state.__wrapped__(tmp_path, monkeypatch)
    old, engine, launch = next(prior)
    root = old.root
    # Bring synthetic historical setup to unpaused g7 via existing canonical ports.
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        old.port.submit(c, "resume", old.m["resume_request"], {}, datetime.now(UTC))
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert install.OperatorProcessor().process_pending(c, limit=1) == 1
        assert c.execute(text("SELECT NOT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()
    stage = tmp_path / "reference-candidate"
    frozen = install.read(HERE / "manifest.json")
    names = frozen["files"]
    # The inherited g7 fixture deliberately rewinds four files for its own Nov16
    # deployment. Reconstruct the actual Nov17 baseline before testing this one.
    for name, row in install.read(LEGACY / "resume-current-sources/manifest.json")["files"].items():
        baseline = HERE.parent / "baseline" / name
        source = baseline if baseline.is_file() else ROOT / name
        assert install.sha(source) == row["after"]
        shutil.copy2(source, root / name)
    # Existing historical fixture links public resources. Give mutations private dirs.
    if (root / "migrations").is_symlink():
        (root / "migrations").unlink()
    shutil.copytree(ROOT / "migrations", root / "migrations", dirs_exist_ok=True)
    (root / "migrations/versions/0037_arch_008_contract_reference.py").unlink()
    shutil.copy2(ROOT / "alembic.ini", root / "alembic.ini")
    # New arithmetic tests read the new frozen sources; historical evidence link
    # would point at the Nov16 candidate where Nov17 records do not exist.
    if (root / "evidence").is_symlink():
        (root / "evidence").unlink()
    (root / "evidence").symlink_to(ROOT / "evidence")
    rows = {}
    for name in names:
        src = HERE / "candidate" / name
        dst = stage / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        actual = root / name
        if frozen["files"][name]["before"]:
            shutil.copy2(HERE.parent / "baseline" / name, actual)
        else:
            actual.unlink(missing_ok=True)
        rows[name] = {"before": install.sha(actual) if actual.exists() else None, "after": install.sha(dst)}
        assert rows[name] == frozen["files"][name]
    m = dict(old.m)
    out = tmp_path / "reference-execution"
    out.mkdir()
    ref = ROOT / "evidence/arch-008/2026-11-17/reference-cost-inputs/sources/records.json"
    m.update(
        state="ISOLATED_SYNTHETIC",
        helper_dependencies={},
        out=str(out),
        candidate=str(stage),
        files=rows,
        original_pause="reference-rehearsal-pause",
        control_request="reference-rehearsal-pause",
        resume_request="reference-rehearsal-resume",
        baseline_control_request=old.m["resume_request"],
        references={"path": str(ref), "sha256": install.sha(ref)},
        installed_tests=frozen["installed_tests"],
    )
    worker = install.Deployment(m)
    worker.launch = old.launch
    monkeypatch.setattr(worker, "pid_exists", lambda pid: launch.state != "off" and launch.pid == pid)

    # Fake H response retains actual identity. No IPC/SDK/model/order needed here.
    def health(reply=None):
        return {
            "DCE.LH2701": {"thread_alive": True, "error_present": False},
            "DCE.I2701": {"thread_alive": True, "error_present": False},
        }

    monkeypatch.setattr(worker, "main_health", health)
    launch.new_pid = os.getpid()
    yield worker, engine, launch
    try:
        next(prior)
    except StopIteration:
        pass


STEPS = ["preflight", "pause", "stop", "install", "verify-installed", "reference-import", "start", "clear-stop", "exit"]


def test_full_source_reference_lifecycle(state, monkeypatch):
    worker, engine, launch = state
    with engine.connect() as c, install.coordination(c):
        worker.deploy(c, STEPS)
    with engine.connect() as c:
        assert tuple(
            c.execute(text("SELECT paused,stop_token IS NULL FROM fao.grok_operator_control WHERE singleton")).one()
        ) == (True, True)
        assert c.execute(text("SELECT count(*) FROM fao.contract_reference_parameter")).scalar_one() == 2
        assert install.phase.economics(c) == worker.m["economics"]
        assert tuple(c.execute(text("SELECT generation,state FROM fao.arch_producer_binding")).one()) == (7, "ACTIVE")
    assert install.read(worker.ready_file)["pid"] == launch.new_pid
    assert (worker.out / "before/src/futures_agent_os/adapters/internal_deployment.py").exists()
    assert not (worker.out / "before/src/futures_agent_os/reference_market_data/proposal_reference.py").exists()

    # Exercise real IPC paired-source proof and owner command; synthetic future night.
    from futures_agent_os.adapters import pilot_current_q4 as port
    from futures_agent_os.reference_market_data import contract_rule_content_sha256
    from test_pilot_current_q4 import build_pair

    ingress, rules, now = build_pair(night=True, day=datetime.now(UTC).date() + timedelta(days=1))
    worker.m["lh_rule_sha256"] = next(
        contract_rule_content_sha256(r) for r in rules.rules if r.instrument.reference_id == "DCE.LH2701"
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(port, "datetime", Clock)
    monkeypatch.setattr(install, "now", lambda c: now)
    monkeypatch.setattr(worker, "main_health", install.Deployment.main_health.__get__(worker))
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,last_quote_at,updated_at) VALUES(TRUE,'RUNNING',:now,:now,:now,:now) ON CONFLICT(singleton) DO UPDATE SET status='RUNNING',started_at=:now,heartbeat_at=:now,last_quote_at=:now,updated_at=:now"
            ),
            {"now": now},
        )

    def status():
        return {s: {"thread_alive": True, "error_present": False} for s in ingress.instruments}

    # Darwin AF_UNIX paths are capped at 104 bytes. A private short alias
    # preserves both the exact runtime bytes and the actual socket transport.
    short = TemporaryDirectory(dir="/tmp", prefix="rf-")
    alias = Path(short.name) / "r"
    alias.symlink_to(worker.root)
    worker.root = alias
    server = port.CurrentQ4Server.start(
        worker.root / ".runtime/maint004", ingress, worker.m["config_version"], rules, status
    )
    try:
        with engine.connect() as c, install.coordination(c):
            worker.readiness(c, execute=False)
            original = worker.gate
            calls = 0

            def stale_after_write(reply, at):
                nonlocal calls
                calls += 1
                return original(reply, at + timedelta(seconds=32) if calls == 3 else at)

            monkeypatch.setattr(worker, "gate", stale_after_write)
            with pytest.raises(ValueError, match="WRONG_MATERIALIZATION_TIME"):
                worker.readiness(c, execute=True)
            with c.begin():
                assert c.execute(text("SELECT paused FROM fao.grok_operator_control")).scalar_one()
                assert not c.execute(
                    text("SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE request_id=:r)"),
                    {"r": worker.m["resume_request"]},
                ).scalar_one()
            monkeypatch.setattr(worker, "gate", original)
            worker.readiness(c, execute=True)
            worker.readiness(c, execute=True)
        with engine.connect() as c:
            assert (
                c.execute(
                    text("SELECT count(*) FROM fao.grok_operator_command WHERE request_id=:r AND status='COMPLETED'"),
                    {"r": worker.m["resume_request"]},
                ).scalar_one()
                == 1
            )
            assert install.phase.economics(c) == worker.m["economics"]
    finally:
        server.close()
        short.cleanup()


@pytest.mark.parametrize("failure", ["health", "reference", "test"])
def test_failure_retains_owned_fence_and_pause(state, monkeypatch, failure):
    worker, engine, launch = state
    if failure == "health":
        monkeypatch.setattr(worker, "main_health", lambda *a: install.require(False, "MAIN_SCHEDULER_UNHEALTHY"))
    if failure == "reference":
        worker.m["references"]["sha256"] = "0" * 64
    if failure == "test":
        worker.m["installed_tests"] = ["missing_test.py"]
    with pytest.raises(install.Gate):
        with engine.connect() as c, install.coordination(c):
            worker.deploy(c, STEPS)
    with engine.connect() as c:
        assert tuple(
            c.execute(text("SELECT paused,stop_token IS NOT NULL FROM fao.grok_operator_control WHERE singleton")).one()
        ) == (True, True)
        assert install.phase.economics(c) == worker.m["economics"]
    assert not worker.ready_file.exists()


def test_wrong_live_pid_rejected_before_pause(state):
    worker, engine, launch = state
    worker.m["old_pid"] += 123
    with pytest.raises(install.Gate, match="OLD_PID_CHANGED"):
        with engine.connect() as c, install.coordination(c):
            worker.deploy(c, STEPS)
    with engine.connect() as c:
        assert tuple(
            c.execute(text("SELECT paused,stop_token IS NULL FROM fao.grok_operator_control WHERE singleton")).one()
        ) == (False, True)


def test_closed_resume_mode_unavailable():
    assert "closed_session_proof" not in (HERE / "controller.py").read_text()
    assert "closed_session_proof" not in (HERE / "source_guard.py").read_text()
