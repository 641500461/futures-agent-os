"""Reviewed-date control restoration never certifies closed-market quotes."""

from copy import deepcopy
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import pytest
from sqlalchemy import text
from test_release_sql import lifecycle, coordination, rows, PHASES  # noqa: F401

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("instrument_closed_test", HERE / "closed_session.py")
session = importlib.util.module_from_spec(spec)
spec.loader.exec_module(session)


def proof(at, payload=None):
    return session.closed_session_proof(
        payload or json.loads((HERE / "dated-session-match.json").read_text()),
        datetime.fromisoformat(at),
        expected_date="2026-11-18",
        instruments=["DCE.LH2701", "DCE.I2701"],
    )


def test_closed_interval_proof_retains_execution_not_certified():
    p = proof("2026-11-18T20:15:00+08:00")
    assert p["execution_readiness"] == "NOT_CERTIFIED" and p["certified_instruments"] == []
    assert p["night_auction_boundary"].isoformat() == "2026-11-18T20:55:00+08:00"


@pytest.mark.parametrize(
    "at",
    [
        "2026-11-18T14:59:59+08:00",
        "2026-11-18T20:55:00+08:00",
        "2026-11-18T21:03:00+08:00",
        "2026-11-19T20:15:00+08:00",
    ],
)
def test_closed_interval_rejects_open_auction_and_different_day(at):
    with pytest.raises(ValueError):
        proof(at)


@pytest.mark.parametrize("fault", ["source_template", "calendar_future", "metadata_future", "missing_instrument"])
def test_closed_interval_requires_exact_metadata_commitments(fault):
    att = json.loads((HERE / "dated-session-match.json").read_text())
    if fault == "source_template":
        att["product_calendar_commitments"][0]["source_periods"]["source_period_templates"]["night"] = []
    elif fault == "missing_instrument":
        att["product_calendar_commitments"].pop()
    else:
        att["provider_calendar_acquired_at" if fault == "calendar_future" else "provider_metadata_acquired_at"] = (
            "2026-11-18T13:00:00+00:00"
        )
    with pytest.raises(ValueError):
        proof("2026-11-18T20:15:00+08:00", att)


def seed_closed(engine, ctl):
    att = json.loads((HERE / "dated-session-match.json").read_text())
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_agent_worker"))
        for item in att["product_calendar_commitments"]:
            content = {
                "instrument": item["instrument"],
                "calendar_source_ref": item["product_source_ref"],
                "trading_date": "2026-11-18",
            }
            claim = {
                "account_id": ctl.m["account_id"],
                "decision_scope": ctl.m["scope"],
                "producer_id": "internal-main",
                "generation": 9,
                "config_version": ctl.config["config_version"],
            }
            params = {
                "id": item["run_id"],
                "sha": item["artifact_sha256"],
                "key": "ISOLATED_CLOSED:" + item["run_id"],
                "content": json.dumps(content),
                "trace": json.dumps({"producer_claim": claim}),
            }
            c.execute(
                text(
                    """INSERT INTO agent_checkpoint.v3_autonomy_workflow_run(run_id,trigger_origin,trigger_idempotency_key,trigger_payload,trigger_canonical,trigger_sha256,state_references_sha256,created_at,updated_at) VALUES(:id,'SCHEDULE',:key,'{}','{}',:sha,:sha,now(),now())"""
                ),
                params,
            )
            c.execute(
                text(
                    "INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256,recorded_at) VALUES(:id,'SNAPSHOT',CAST(:content AS jsonb),:sha,now())"
                ),
                params,
            )
            c.execute(
                text(
                    "INSERT INTO agent_shadow.expert_trace(run_id,task_key,request_sha256,content,content_sha256,recorded_at) VALUES(:id,'arch007:producer-claim',:sha,CAST(:trace AS jsonb),:sha,now())"
                ),
                params,
            )
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,updated_at) VALUES(TRUE,'RECOVERING',:started,:started,:started)"
            ),
            {"started": ctl.started_time},
        )
        c.execute(
            text("INSERT INTO fao.grok_simulation_outage(started_at,reason) VALUES(:s,'SERVICE_RESTART_GAP')"),
            {"s": ctl.started_time},
        )


def test_full_closed_control_sql_lifecycle_health_and_postwrite_rollback(lifecycle, monkeypatch):  # noqa: F811
    engine, mod, ctl, launch, *_ = lifecycle
    from futures_agent_os.adapters import pilot_current_q4 as ipc
    import hashlib

    target = HERE / "dated-session-match.json"
    ctl.m["resume"] = {"phase_start": "2026-11-18T07:00:00+00:00", "phase_end": "2026-11-18T12:55:00+00:00"}
    ctl.m["closed_control"] = {
        "path": str(target),
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        "expected_date": "2026-11-18",
    }
    status = {s: {"thread_alive": True, "error_present": False} for s in ctl.next_config["instruments"]}

    def fetch(directory, pid, *, health_only=False):
        assert health_only, "closed control must never request current execution quotes"
        return {
            "kind": "MAINTENANCE_MAIN_STATUS",
            "pid": pid,
            "account_id": ctl.next_config["account_id"],
            "scope": ctl.m["scope"],
            "config_version": ctl.next_config["config_version"],
            "schedulers": deepcopy(status),
        }

    monkeypatch.setattr(ipc, "fetch_pair", fetch)

    def commands(c):
        for phase in PHASES[:-1]:
            yield phase
        seed_closed(engine, ctl)
        now = datetime.fromisoformat("2026-11-18T12:45:00+00:00")
        assert ctl.started_time < now
        monkeypatch.setattr(ctl.guard, "database_now", lambda connection: now)
        ctl.isolated = False
        status["DCE.I2701"]["error_present"] = True
        with pytest.raises(mod.Gate, match="MAIN_SCHEDULER_UNHEALTHY"):
            with mod.transaction(c):
                ctl.locked(c, fence=False)
                ctl.resume(c)
        status["DCE.I2701"]["error_present"] = False
        original = ctl.closed_proof
        hits = 0

        def refuse_after_write(connection, at):
            nonlocal hits
            hits += 1
            if hits == 2:
                raise mod.Gate("POSTWRITE_CLOSED_PROOF_FAILED")
            return original(connection, at)

        monkeypatch.setattr(ctl, "closed_proof", refuse_after_write)
        with pytest.raises(mod.Gate, match="POSTWRITE_CLOSED_PROOF_FAILED"):
            with mod.transaction(c):
                ctl.locked(c, fence=False)
                ctl.resume(c)
        assert rows(engine)["control"]["paused"]
        monkeypatch.setattr(ctl, "closed_proof", original)
        yield "resume"

    with coordination(engine) as c:
        ctl.run(c, commands(c))
    assert not rows(engine)["control"]["paused"]
    assert ctl.stage == "resumed"
