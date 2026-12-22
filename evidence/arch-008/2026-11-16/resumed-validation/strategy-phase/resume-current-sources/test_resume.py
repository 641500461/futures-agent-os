"""Isolated migrated SQL, true owner and IPC, synthetic clock/launchd/Q4 inputs."""

from datetime import datetime, UTC, timedelta
import os
from pathlib import Path
import shutil

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from futures_agent_os.adapters.grok_service_control import LaunchdServiceControl
from futures_agent_os.adapters import pilot_current_q4 as port
from futures_agent_os.reference_market_data import contract_rule_content_sha256
import controller as install
import source_guard
from test_pilot_current_q4 import build_pair

HERE = Path(__file__).resolve().parent
previous = install.load(HERE.parent / "release/sql_fixture.py", "fixture_strategy7")
ROOT = Path.cwd()
URL = os.environ["RAM_PAIR_TEST_DB"]
parsed = make_url(URL)
assert (
    parsed.username == "qiu"
    and parsed.query.get("host") == "/tmp"
    and parsed.database.startswith("fao_arch004_shadow_pair_")
)
CANDIDATE = ROOT / ".runtime/arch008-ram-pair-candidate"


def args(now, lh):
    return dict(
        pid=os.getpid(),
        account_id="00000000-0000-7636-a58b-971d39e5c4f2",
        scope="main-lh-i-simulation",
        config_version="test",
        process_started=now - timedelta(minutes=5),
        now=now,
        lh_rule_sha256=lh,
    )


def proof(night=False):
    ingress, rules, now = build_pair(night)
    lh = next(contract_rule_content_sha256(r) for r in rules.rules if r.instrument.reference_id == "DCE.LH2701")
    return port.paired_read(ingress, "test", rules, now), args(now, lh)


@pytest.mark.parametrize("night", [False, True])
def test_readiness_accepts_real_typed_day_or_observed_night(night):
    s, a = proof(night)
    assert source_guard.validate_pair(s, **a)["proof"]["execution_authority"] is False


@pytest.mark.parametrize(
    "change",
    [
        "future-event",
        "old-event",
        "previous-process",
        "wrong-pid",
        "wrong-config",
        "wrong-calendar",
        "bad-phase",
        "missing-LH",
        "crossed-book",
        "wrong-rule",
        "LH-night-scheduled",
        "wrong-version",
        "synthetic-source",
    ],
)
def test_negative_source_cases(change):
    s, a = proof(change in ["wrong-rule", "LH-night-scheduled", "wrong-version"])
    row = s["sources"][0]
    if change == "future-event":
        row["event_time"] = (a["now"] + timedelta(seconds=1)).isoformat()
    if change == "old-event":
        row["event_time"] = (a["now"] - timedelta(seconds=31)).isoformat()
    if change == "previous-process":
        a["process_started"] = a["now"] - timedelta(milliseconds=200)
    if change == "wrong-pid":
        s["pid"] += 1
    if change == "wrong-config":
        s["config_version"] = "previous"
    if change == "wrong-calendar":
        row["calendar_source_ref"] = "local-simulation:weekday-assumption"
    if change == "bad-phase":
        row["phase_end"] = a["now"].isoformat()
    if change == "missing-LH":
        s["sources"].pop()
    if change == "crossed-book":
        row["bid"] = "9999"
    if change == "wrong-rule":
        s["not_applicable"][0]["rule_sha256"] = "f" * 64
    if change == "wrong-version":
        s["not_applicable"][0]["rule_version"] = 2
    if change == "LH-night-scheduled":
        s["not_applicable"][0]["periods"].append(("21:00:00", "23:00:00"))
    if change == "synthetic-source":
        row["source_ref"] = "external-probe"
    with pytest.raises(ValueError):
        source_guard.validate_pair(s, **a)


@pytest.fixture
def state(tmp_path, monkeypatch):
    eng = create_engine(URL, hide_parameters=True)
    previous.reset(eng)
    oldmod, old, root, oldout, _, _ = previous.build(tmp_path, eng, URL)
    launch = previous.FakeLaunch(root, old.m["scope"])
    old.control = LaunchdServiceControl(label=old.m["label"], plist=Path(old.m["plist"]), runner=launch)
    monkeypatch.setattr(old, "pid_exists", lambda pid: launch.state != "off" and launch.pid == pid)
    with eng.connect() as c, install.coordination(c):
        old.run(
            c,
            [
                "preflight",
                "pause",
                "stop",
                "install",
                "verify-installed",
                "authority",
                "activate",
                "active",
                "start",
                "clear-stop",
                "exit",
            ],
        )
    assert old.generation == 7 and old.stage == "cleared"
    latest = install.read(root / ".runtime/maint004/installed.json")
    m = install.read(HERE / "manifest.json")
    out = tmp_path / "current"
    out.mkdir()
    m.update(
        repository=str(root),
        out=str(out),
        old_pid=launch.new_pid,
        label=old.m["label"],
        plist=old.m["plist"],
        plist_sha256=old.m["plist_sha256"],
        program_arguments=old.m["program_arguments"],
        db_url=URL,
        database_name=parsed.database,
        bundle=old.m["bundle"],
        config_version=latest["config_version"],
        original_pause=old.m["pause_request"],
        resume_request=old.m["resume_request"],
    )
    m["unchanged"] = {
        n: install.sha(root / n)
        for n in (
            ".runtime/maint004/installed.json",
            ".runtime/maint004/experts.json",
            ".runtime/maint004/full.json",
            ".runtime/maint004/execution-policy.json",
        )
    }
    with eng.connect() as c:
        m["economics"] = install.phase.economics(c)
    # Temporary checkout includes all public script/test resources; writes never touch production.
    shutil.copytree(CANDIDATE / "tests", root / "tests", dirs_exist_ok=True)
    shutil.copytree(CANDIDATE / "scripts", root / "scripts", dirs_exist_ok=True)
    for res in ("prompts", "schemas", "docs", "examples", "datasets", "evidence", "migrations", "pyproject.toml"):
        dest = root / res
        if not dest.exists():
            dest.symlink_to(CANDIDATE / res)
    for name, hashes in m["files"].items():
        dest = root / name
        if hashes["before"] is None:
            dest.unlink(missing_ok=True)
        else:
            src = ROOT / name
            if install.sha(src) != hashes["before"]:
                src = HERE / "execution/before" / name
            shutil.copy2(src, dest)
    worker = install.Deployment(m)
    worker.launch = old.control
    monkeypatch.setattr(worker, "pid_exists", lambda pid: launch.state != "off" and launch.pid == pid)
    launch.new_pid = os.getpid()
    yield worker, eng, launch
    eng.dispose()


def test_source_only_lifecycle_and_exact_canonical_resume(state, monkeypatch):
    worker, eng, launch = state
    with eng.connect() as c, install.coordination(c):
        worker.deploy(c, ["preflight", "stop", "install", "verify-installed", "start", "clear-stop", "exit"])
    assert install.read(worker.ready_file)["paused"]
    assert launch.calls.count("bootstrap") == 2
    day = datetime.now(UTC).date() + timedelta(days=1)
    ingress, release, now = build_pair(night=True, day=day)
    worker.m["lh_rule_sha256"] = next(
        contract_rule_content_sha256(r) for r in release.rules if r.instrument.reference_id == "DCE.LH2701"
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(port, "datetime", Clock)
    monkeypatch.setattr(install, "now", lambda c: now)
    with eng.begin() as c:
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,updated_at,last_quote_at) VALUES(TRUE,'RUNNING',:now,:now,:now,:now) ON CONFLICT(singleton) DO UPDATE SET status='RUNNING',heartbeat_at=:now"
            ),
            {"now": now},
        )

    def status():
        return {s: {"thread_alive": True, "error_present": False} for s in ingress.instruments}

    server = port.CurrentQ4Server.start(
        worker.root / ".runtime/maint004", ingress, worker.m["config_version"], release, status
    )
    try:
        with eng.connect() as c, install.coordination(c):
            worker.readiness(c, execute=False)
            original = worker.gate
            n = 0

            def expiry_after_write(reply, at):
                nonlocal n
                n += 1
                return original(reply, at + timedelta(seconds=32) if n == 3 else at)

            monkeypatch.setattr(worker, "gate", expiry_after_write)
            with pytest.raises(ValueError, match="WRONG_MATERIALIZATION_TIME"):
                worker.readiness(c, execute=True)
            with c.begin():
                assert c.execute(text("SELECT paused FROM fao.grok_operator_control")).scalar_one()
                assert not c.execute(
                    text("SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE command='resume')")
                ).scalar_one()
            monkeypatch.setattr(worker, "gate", original)
            worker.readiness(c, execute=True)
            worker.readiness(c, execute=True)
        with eng.connect() as c:
            assert (
                c.execute(
                    text("SELECT count(*) FROM fao.grok_operator_command WHERE command='resume' AND status='COMPLETED'")
                ).scalar_one()
                == 1
            )
            assert c.execute(text("SELECT generation FROM fao.arch_producer_binding")).scalar_one() == 7
            assert c.execute(text("SELECT max(version) FROM fao.autonomy_mode_binding")).scalar_one() == 4
            assert install.phase.economics(c) == worker.m["economics"]
    finally:
        server.close()


@pytest.mark.parametrize(
    "clock",
    [
        "2026-11-16T14:59:59+08:00",
        "2026-11-16T20:55:00+08:00",
        "2026-11-16T21:03:00+08:00",
        "2026-11-17T16:20:00+08:00",
    ],
)
def test_closed_proof_rejects_open_auction_and_different_day(clock):
    with pytest.raises(ValueError):
        source_guard.closed_session_proof(
            install.read(HERE / "dated-session-match.json"), datetime.fromisoformat(clock)
        )


def test_changed_template_rejects_before_control():
    att = install.read(HERE / "dated-session-match.json")
    att["product_calendar_commitments"][0]["source_periods"]["source_period_templates"]["night"] = []
    with pytest.raises(ValueError, match="UNVERIFIED_PERIOD_CONTENT"):
        source_guard.closed_session_proof(att, datetime.fromisoformat("2026-11-16T16:00:00+08:00"))


def test_closed_session_control_is_not_source_readiness(state, monkeypatch, request):
    import json

    worker, eng, launch = state
    with eng.connect() as c, install.coordination(c):
        worker.deploy(c, ["preflight", "stop", "install", "verify-installed", "start", "clear-stop", "exit"])
    local = datetime.fromisoformat("2026-11-16T16:00:00+08:00")
    monkeypatch.setattr(install, "now", lambda c: local)
    monkeypatch.setattr(worker, "read_source", lambda: pytest.fail("CLOSED_SESSION_REQUESTED_CURRENT_QUOTES"))
    ingress, release, _ = build_pair()
    statuses = {s: {"thread_alive": True, "error_present": False} for s in ingress.instruments}
    server = port.CurrentQ4Server.start(
        worker.root / ".runtime/maint004", ingress, worker.m["config_version"], release, lambda: statuses
    )
    request.addfinalizer(server.close)
    att = install.read(HERE / "dated-session-match.json")
    with eng.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_agent_worker"))
        for item in att["product_calendar_commitments"]:
            row = {
                "instrument": item["instrument"],
                "calendar_source_ref": item["product_source_ref"],
                "trading_date": "2026-11-16",
            }
            params = {
                "id": item["run_id"],
                "sha": item["artifact_sha256"],
                "key": "ISOLATED:" + item["run_id"],
                "content": json.dumps(row),
                "trace": json.dumps(
                    {
                        "producer_claim": {
                            "account_id": worker.m["account_id"],
                            "decision_scope": worker.m["scope"],
                            "producer_id": "internal-main",
                            "generation": 7,
                            "config_version": worker.m["config_version"],
                        }
                    }
                ),
            }
            c.execute(
                text("""INSERT INTO agent_checkpoint.v3_autonomy_workflow_run(run_id,trigger_origin,trigger_idempotency_key,
                trigger_payload,trigger_canonical,trigger_sha256,state_references_sha256,created_at,updated_at)
                VALUES(:id,'SCHEDULE',:key,'{}','{}',:sha,:sha,now(),now())"""),
                params,
            )
            c.execute(
                text(
                    "INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256,recorded_at) VALUES(:id,'SNAPSHOT',cast(:content as jsonb),:sha,now())"
                ),
                params,
            )
            c.execute(
                text("""INSERT INTO agent_shadow.expert_trace(run_id,task_key,request_sha256,content,content_sha256,recorded_at)
                    VALUES(:id,'arch007:producer-claim',:sha,cast(:trace as jsonb),:sha,now())"""),
                params,
            )
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(
            text("""INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,updated_at)
                    VALUES(TRUE,'RECOVERING',:started,:started,:started)"""),
            {"started": worker.started},
        )
        c.execute(
            text("INSERT INTO fao.grok_simulation_outage(started_at,reason) VALUES(:s,'SERVICE_RESTART_GAP')"),
            {"s": worker.started},
        )
    with eng.connect() as c, install.coordination(c):
        statuses["DCE.I2701"]["error_present"] = True
        with pytest.raises(install.Gate, match="MAIN_SCHEDULER_UNHEALTHY"):
            worker.readiness(c, execute=True, closed=True)
        statuses["DCE.I2701"]["error_present"] = False
        statuses["DCE.LH2701"]["thread_alive"] = False
        with pytest.raises(install.Gate, match="MAIN_SCHEDULER_UNHEALTHY"):
            worker.readiness(c, execute=True, closed=True)
        statuses["DCE.LH2701"]["thread_alive"] = True
        worker.readiness(c, execute=False, closed=True)
        worker.readiness(c, execute=True, closed=True)
        worker.readiness(c, execute=True, closed=True)
    with eng.begin() as c:
        assert c.execute(text("SELECT NOT paused AND stop_token IS NULL FROM fao.grok_operator_control")).scalar_one()
        assert (
            c.execute(text("SELECT count(*) FROM fao.grok_operator_command WHERE command='resume'")).scalar_one() == 1
        )
        assert c.execute(
            text("SELECT status='RECOVERING' AND last_quote_at IS NULL FROM fao.grok_simulation_service")
        ).scalar_one()
        assert (
            c.execute(text("SELECT count(*) FROM fao.grok_simulation_outage WHERE ended_at IS NULL")).scalar_one() == 1
        )
        assert install.phase.economics(c) == worker.m["economics"]
    proof = install.read(sorted(worker.out.glob("maintenance-pair-*.json"))[-1])
    assert proof["source"]["certified_instruments"] == [] and proof["source"]["execution_readiness"] == "NOT_CERTIFIED"
