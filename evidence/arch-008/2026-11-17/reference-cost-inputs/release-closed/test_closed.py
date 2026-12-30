from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from sqlalchemy import text
import importlib.util
import pytest
from futures_agent_os.adapters import pilot_current_q4 as port
from test_pilot_current_q4 import build_pair

HERE = Path(__file__).resolve().parent


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


install = load(HERE / "controller.py", "reference_closed_test_controller")
active_tests = load(HERE.parent / "release/test_release.py", "reference_cost_rehearsal")
state = active_tests.state


@pytest.mark.parametrize(
    "clock",
    [
        "2026-11-17T14:59:59+08:00",
        "2026-11-17T20:55:00+08:00",
        "2026-11-17T21:03:00+08:00",
        "2026-11-18T16:20:00+08:00",
    ],
)
def test_closed_proof_rejects_open_auction_and_different_day(clock):
    with pytest.raises(ValueError):
        install.session.closed_session_proof(
            install.read(HERE / "dated-session-match.json"), datetime.fromisoformat(clock)
        )


def test_changed_template_rejects_before_control():
    att = install.read(HERE / "dated-session-match.json")
    att["product_calendar_commitments"][0]["source_periods"]["source_period_templates"]["night"] = []
    with pytest.raises(ValueError, match="UNVERIFIED_PERIOD_CONTENT"):
        install.session.closed_session_proof(att, datetime.fromisoformat("2026-11-17T16:00:00+08:00"))


def test_closed_session_control_is_not_source_readiness(state, monkeypatch, request):
    import json

    base, eng, launch = state
    worker = install.Deployment(base.m)
    worker.attestation_sha256 = install.sha(HERE / "dated-session-match.json")
    worker.launch = base.launch
    monkeypatch.setattr(worker, "pid_exists", base.pid_exists)
    monkeypatch.setattr(worker, "main_health", base.main_health)
    with eng.connect() as c, install.active.coordination(c):
        worker.deploy(c, active_tests.STEPS)
    local = datetime.fromisoformat("2026-11-17T16:00:00+08:00")
    monkeypatch.setattr(install, "now", lambda c: local)
    monkeypatch.setattr(worker, "read_source", lambda: pytest.fail("CLOSED_SESSION_REQUESTED_CURRENT_QUOTES"))
    monkeypatch.setattr(worker, "main_health", install.active.Deployment.main_health.__get__(worker))
    temp = TemporaryDirectory(dir="/tmp", prefix="rc-")
    request.addfinalizer(temp.cleanup)
    alias = Path(temp.name) / "r"
    alias.symlink_to(worker.root)
    worker.root = alias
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
                "trading_date": "2026-11-17",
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
    with eng.connect() as c, install.active.coordination(c):
        statuses["DCE.I2701"]["error_present"] = True
        with pytest.raises(install.active.Gate, match="MAIN_SCHEDULER_UNHEALTHY"):
            worker.readiness(c, execute=True)
        statuses["DCE.I2701"]["error_present"] = False
        statuses["DCE.LH2701"]["thread_alive"] = False
        with pytest.raises(install.active.Gate, match="MAIN_SCHEDULER_UNHEALTHY"):
            worker.readiness(c, execute=True)
        statuses["DCE.LH2701"]["thread_alive"] = True
        original = worker.closed
        hits = 0

        def reject_postwrite(connection):
            nonlocal hits
            hits += 1
            if hits == 2:
                raise install.active.Gate("POSTWRITE_CLOSED_PROOF_FAILED")
            return original(connection)

        monkeypatch.setattr(worker, "closed", reject_postwrite)
        with pytest.raises(install.active.Gate, match="POSTWRITE_CLOSED_PROOF_FAILED"):
            worker.readiness(c, execute=True)
        with c.begin():
            assert c.execute(
                text("SELECT paused AND stop_token IS NULL FROM fao.grok_operator_control WHERE singleton")
            ).scalar_one()
            assert not c.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE request_id='reference-rehearsal-resume')"
                )
            ).scalar_one()
        monkeypatch.setattr(worker, "closed", original)
        worker.readiness(c, execute=False)
        worker.readiness(c, execute=True)
        worker.readiness(c, execute=True)
    with eng.begin() as c:
        assert c.execute(text("SELECT NOT paused AND stop_token IS NULL FROM fao.grok_operator_control")).scalar_one()
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM fao.grok_operator_command WHERE request_id='reference-rehearsal-resume' AND status='COMPLETED'"
                )
            ).scalar_one()
            == 1
        )
        assert c.execute(
            text("SELECT status='RECOVERING' AND last_quote_at IS NULL FROM fao.grok_simulation_service")
        ).scalar_one()
        assert (
            c.execute(text("SELECT count(*) FROM fao.grok_simulation_outage WHERE ended_at IS NULL")).scalar_one() == 1
        )
        assert install.active.phase.economics(c) == worker.m["economics"]
    proof = install.read(sorted(worker.out.glob("closed-control-*.json"))[-1])
    assert proof["source"]["certified_instruments"] == [] and proof["source"]["execution_readiness"] == "NOT_CERTIFIED"
