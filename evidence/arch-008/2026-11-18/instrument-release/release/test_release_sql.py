"""Actual migrated SQL/full controller, fake launchd; never field evidence."""

from contextlib import contextmanager
from datetime import datetime, UTC
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from futures_agent_os.adapters.grok_service_control import CONTROL_LOCK_KEY, LaunchdServiceControl, request_stop
from futures_agent_os.agent_orchestration.scoped_activation import continuous_activation
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from sql_fixture import build, reset, FakeLaunch, seed_sources, CUTOFF

URL = os.environ["ARCH008_PHASE_SQL_URL"]
parsed = make_url(URL)
assert (
    parsed.database.startswith("fao_arch004_shadow_strategy_phase_")
    and parsed.username == "qiu"
    and parsed.query.get("host") == "/tmp"
)
PHASES = [
    "preflight",
    "pause",
    "stop",
    "install",
    "verify-installed",
    "migrate",
    "authority",
    "activate",
    "active",
    "start",
    "clear-stop",
    "resume",
]


@pytest.fixture
def lifecycle(tmp_path, monkeypatch):
    engine = create_engine(URL, hide_parameters=True)
    reset(engine)
    mod, ctl, root, out, new_experts, old_full = build(tmp_path, engine, URL)
    launch = FakeLaunch(root, ctl.m["scope"])
    ctl.control = LaunchdServiceControl(label=ctl.m["label"], plist=Path(ctl.m["plist"]), runner=launch)
    monkeypatch.setattr(
        ctl,
        "pid_exists",
        lambda pid: launch.state != "off" if pid == 59918 else launch.state == "running" and pid == launch.new_pid,
    )
    yield engine, mod, ctl, launch, new_experts, old_full
    engine.dispose()


@contextmanager
def coordination(engine):
    with engine.connect() as c:
        c.execute(text("SELECT pg_advisory_lock(:k)"), {"k": CONTROL_LOCK_KEY})
        c.commit()
        try:
            yield c
        finally:
            c.rollback()
            c.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": CONTROL_LOCK_KEY})
            c.commit()


def rows(engine):
    with engine.connect() as c:
        return {
            "producer": dict(
                c.execute(text("SELECT generation,state,config_version FROM fao.arch_producer_binding"))
                .mappings()
                .one()
            ),
            "bindings": [
                dict(r)
                for r in c.execute(
                    text(
                        "SELECT version,run_versions_sha256,scope_snapshot,scope_sha256,expires_at FROM fao.autonomy_mode_binding ORDER BY version"
                    )
                ).mappings()
            ],
            "control": dict(
                c.execute(
                    text(
                        "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
                    )
                )
                .mappings()
                .one()
            ),
            "pending": c.execute(
                text("SELECT count(*) FROM fao.grok_operator_command WHERE status='PENDING'")
            ).scalar_one(),
        }


def test_complete_controller_lifecycle_typed_mode3_to4_g5_g6_g7_and_resume(lifecycle):
    engine, mod, ctl, launch, new_experts, old_full = lifecycle
    originals = {k: v for k, v in new_experts["profiles"].items() if k != "main_synthesize"}
    old_bundle = ctl.config["qualified_run_versions"][0]
    assert ctl.m["bundle"] == old_bundle
    observed = []

    def commands():
        for phase in PHASES:
            if phase == "resume":
                seed_sources(engine, ctl)
            yield phase
            state = rows(engine)
            observed.append((phase, state))
            if phase == "authority":
                assert [b["version"] for b in state["bindings"]] == [5, 6]
                assert state["bindings"][0]["run_versions_sha256"] == old_bundle
                assert state["bindings"][1]["run_versions_sha256"] == ctl.m["bundle"]
                assert state["bindings"][1]["scope_snapshot"] == state["bindings"][0]["scope_snapshot"]
                assert state["bindings"][1]["scope_sha256"] == state["bindings"][0]["scope_sha256"]
                assert all(b["expires_at"] == CUTOFF for b in state["bindings"])
                assert state["producer"]["generation"] == 10 and state["producer"]["state"] == "PAUSED_NEW_OPEN"
            if phase == "activate":
                for name in ["experts", "full"]:
                    current = json.loads((ctl.root / f".runtime/maint004/{name}.json").read_text())
                    assert current["activation"]["active_until"] == CUTOFF.isoformat()
                    assert current["activation"]["installed_authority"]["run_versions_sha256"] == ctl.m["bundle"]
                current = json.loads((ctl.root / ".runtime/maint004/experts.json").read_text())
                assert {k: v for k, v in current["profiles"].items() if k != "main_synthesize"} == originals
                assert (
                    json.loads((ctl.root / ".runtime/maint004/full.json").read_text())["profiles"]
                    == old_full["profiles"]
                )
            if phase == "clear-stop":
                assert state["control"]["paused"] and not state["control"]["fenced"]

    with coordination(engine) as c:
        ctl.run(c, commands())
    state = rows(engine)
    assert state["producer"]["generation"] == 11 and state["producer"]["state"] == "ACTIVE"
    assert not state["control"]["paused"] and not state["control"]["fenced"]
    assert state["control"]["request_id"] == ctl.m["resume_request"] and ctl.stage == "resumed"
    assert launch.bootout_polls >= 2 and launch.calls.count("bootout") == 1
    assert "bootstrap" in launch.calls and ctl.pid == launch.new_pid
    assert (ctl.out / "installed-replay.log").is_file() and (ctl.out / "activation.log").is_file()
    proofs = list(ctl.out.glob("resume-attempt-*.json"))
    assert proofs
    assert any(json.loads(p.read_text()).get("pre_write_eligible") for p in proofs)
    assert any(json.loads(p.read_text()).get("post_write_eligible") for p in proofs)
    assert any("before-write" in p.name for p in proofs)


def test_unrelated_pending_and_unknown_fence_refuse_without_draining(lifecycle):
    engine, mod, ctl, launch, *_ = lifecycle
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_runtime"))
        ctl.port.submit(c, "pause", "unrelated-test-command", {}, datetime.now(UTC))
    before = rows(engine)
    with coordination(engine) as c, pytest.raises(mod.Gate, match="UNRELATED_PENDING_COMMAND"):
        ctl.run(c, ["preflight", "pause"])
    assert rows(engine) == before and "bootout" not in launch.calls


def test_preexisting_unknown_fence_is_not_adopted(lifecycle):
    engine, mod, ctl, launch, *_ = lifecycle
    with engine.begin() as c:
        c.execute(text("SET LOCAL ROLE fao_business_owner"))
        c.execute(text("UPDATE fao.grok_operator_control SET paused=TRUE"))
        guard, token = request_stop(c)
        assert guard["allowed"] and token is not None
    with coordination(engine) as c, pytest.raises(mod.Gate, match="UNKNOWN_FENCE_PRESENT"):
        ctl.run(c, ["preflight"])
    assert rows(engine)["control"]["fenced"] and ctl.token is None and "bootout" not in launch.calls


def test_exact_pause_consumer_failure_rolls_back_command_and_control(lifecycle, monkeypatch):
    engine, mod, ctl, launch, *_ = lifecycle
    original = ctl.processor.process_pending

    def fail(c, **kwargs):
        assert original(c, **kwargs) == 1
        raise RuntimeError("INJECTED_AFTER_CONSUMPTION")

    monkeypatch.setattr(ctl.processor, "process_pending", fail)
    before = rows(engine)
    with coordination(engine) as c, pytest.raises(RuntimeError, match="INJECTED_AFTER_CONSUMPTION"):
        ctl.run(c, ["preflight", "pause"])
    assert rows(engine) == before and ctl.token is None


def test_authority_insert_and_generation_transition_are_one_transaction(lifecycle, monkeypatch):
    engine, mod, ctl, launch, *_ = lifecycle
    original = mod.transition

    def fail_after_transition(c, **kwargs):
        result = original(c, **kwargs)
        if kwargs["state"] == "PAUSED_NEW_OPEN":
            raise RuntimeError("INJECTED_AFTER_AUTHORITY_TRANSITION")
        return result

    monkeypatch.setattr(mod, "transition", fail_after_transition)
    with coordination(engine) as c, pytest.raises(RuntimeError, match="INJECTED_AFTER_AUTHORITY_TRANSITION"):
        ctl.run(c, PHASES[:7])
    state = rows(engine)
    assert [b["version"] for b in state["bindings"]] == [5]
    assert state["producer"]["generation"] == 9 and state["control"]["paused"] and state["control"]["fenced"]
    assert json.loads((ctl.root / ".runtime/maint004/installed.json").read_text()) == ctl.config
    assert launch.state == "off"


def test_new_bundle_cannot_activate_under_old_binding3(lifecycle):
    engine, mod, ctl, *_ = lifecycle
    with coordination(engine) as c:
        ctl.run(c, PHASES[:5])
    config = {**ctl.next_config}
    path = ctl.out / "premature-config.json"
    path.write_text(json.dumps(config))
    registry = json.loads((ctl.root / ".runtime/maint004/experts.json").read_text())
    with pytest.raises(ValueError):
        continuous_activation(
            active_until=CUTOFF.isoformat(),
            installed_runtime=path,
            database_url=URL,
            registry=registry,
            kind="expert",
            account_id=config["account_id"],
            decision_scope=config["decision_scope"],
            strategy_ref=config["strategy_ref"],
            now=datetime.now(UTC),
        )
    assert [b["version"] for b in rows(engine)["bindings"]] == [5]


def test_missing_new_qualification_is_rejected_without_a_model_call(lifecycle):
    engine, mod, ctl, *_ = lifecycle
    candidate = Path(ctl.m["files"][".runtime/maint004/experts.json"]["source"])
    reg = json.loads(candidate.read_text())
    old = json.loads((ctl.root / ".runtime/maint004/experts.json").read_text())
    reg["profiles"]["main_synthesize"]["qualification"] = old["profiles"]["main_synthesize"]["qualification"]
    candidate.write_text(json.dumps(reg))
    with pytest.raises(ValueError, match="EXACT_CURRENT_RUNTIME_QUALIFICATION_REQUIRED"):
        runtime_versions(candidate, Path(ctl.config["full_phase_registry"]), Path(ctl.config["execution_policy"]))


def test_same_session_readiness_wait_missing_stale_health_then_fresh_resume(lifecycle):
    engine, mod, ctl, launch, *_ = lifecycle

    def commands():
        for phase in PHASES[:-1]:
            yield phase
        for scenario in ("missing_lh", "missing_i", "stale_quote", "stale_heartbeat", "outage"):
            with engine.begin() as c:
                c.execute(
                    text(
                        "TRUNCATE agent_shadow.artifact,agent_shadow.expert_trace,agent_checkpoint.v3_autonomy_workflow_run CASCADE"
                    )
                )
                c.execute(text("TRUNCATE fao.grok_simulation_outage"))
            seed_sources(
                engine,
                ctl,
                missing={"missing_lh": "DCE.LH2701", "missing_i": "DCE.I2701"}.get(scenario),
                stale=scenario == "stale_quote",
            )
            if scenario == "stale_heartbeat":
                with engine.begin() as c:
                    c.execute(
                        text(
                            "UPDATE fao.grok_simulation_service SET heartbeat_at=clock_timestamp()-interval '11 seconds'"
                        )
                    )
            if scenario == "outage":
                with engine.begin() as c:
                    c.execute(
                        text(
                            "INSERT INTO fao.grok_simulation_outage(started_at,reason) VALUES(clock_timestamp(),'CAPTURE_UNAVAILABLE')"
                        )
                    )
            yield "check-sources"
            assert ctl.stage == "cleared" and rows(engine)["control"]["paused"]
            yield "resume"
            assert ctl.stage == "cleared" and rows(engine)["control"]["paused"]
            with engine.connect() as c:
                assert not c.execute(
                    text("SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command WHERE request_id=:id)"),
                    {"id": ctl.m["resume_request"]},
                ).scalar_one()
        with engine.begin() as c:
            c.execute(text("TRUNCATE fao.grok_simulation_outage"))
        seed_sources(engine, ctl)
        yield "check-sources"
        proof = json.loads(sorted(ctl.out.glob("source-check-*.json"))[-1].read_text())
        assert proof["eligible"] and proof["settings"] == {"read_only": "on", "isolation": "repeatable read"}
        yield "resume"

    with coordination(engine) as c:
        ctl.run(c, commands())
    assert ctl.stage == "resumed" and not rows(engine)["control"]["paused"]


def test_sql_commit_before_config_persistence_failure_stays_paused_fenced(lifecycle, monkeypatch):
    engine, mod, ctl, launch, *_ = lifecycle
    original = Path.write_text

    def fail_config(path, data, *args, **kwargs):
        if path == ctl.root / ".runtime/maint004/installed.json" and json.loads(data).get("binding_version") == 6:
            raise OSError("INJECTED_AFTER_SQL_COMMIT_BEFORE_CONFIG_WRITE")
        return original(path, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_config)
    with coordination(engine) as c, pytest.raises(OSError, match="INJECTED_AFTER_SQL_COMMIT_BEFORE_CONFIG_WRITE"):
        ctl.run(c, PHASES[:7])
    state = rows(engine)
    assert state["producer"]["generation"] == 10 and [b["version"] for b in state["bindings"]] == [5, 6]
    assert state["control"]["paused"] and state["control"]["fenced"] and launch.state == "off"
    assert json.loads((ctl.root / ".runtime/maint004/installed.json").read_text()) == ctl.config
    assert ctl.token is not None and not (ctl.out / "activation.log").exists()


def test_complete_lifecycle_current_paired_source_materializes_after_sql_clock(lifecycle, monkeypatch):
    """Actual SQL lifecycle with production paired-source validator; synthetic ingress reply."""
    from datetime import time, timedelta
    import socket
    from threading import Thread
    from futures_agent_os.adapters.pilot_current_q4 import socket_path
    from copy import deepcopy
    from zoneinfo import ZoneInfo
    from test_pilot_current_q4 import build_pair
    from futures_agent_os.adapters.pilot_current_q4 import paired_read
    from futures_agent_os.reference_market_data import contract_rule_content_sha256

    engine, mod, ctl, launch, *_ = lifecycle
    sh = ZoneInfo("Asia/Shanghai")
    initial = datetime.now(UTC)
    local = initial.astimezone(sh)
    phase_start = datetime.combine(local.date(), time(10, 30), sh)
    phase_end = datetime.combine(local.date(), time(11, 30), sh)
    assert phase_start <= initial < phase_end, "REHEARSE_ONLY_CURRENT_AUTHORIZED_OPEN_WINDOW"
    ctl.m["resume"] = {"phase_start": phase_start.isoformat(), "phase_end": phase_end.isoformat()}
    ingress, rules, fixture_now = build_pair(day=local.date())
    ctl.m["lh_rule_sha256"] = next(
        contract_rule_content_sha256(r) for r in rules.rules if r.instrument.reference_id == "DCE.LH2701"
    )
    template = paired_read(ingress, ctl.next_config["config_version"], rules, fixture_now)
    before_materialization = []

    def paired(c):
        # This is strictly after the controller's initial SQL clock/identity reads.
        cutoff = datetime.now(UTC)
        assert cutoff > before_materialization[-1]
        reply = deepcopy(template)
        reply.update(
            pid=ctl.pid,
            cutoff=cutoff.isoformat(),
            schedulers={i: {"thread_alive": True, "error_present": False} for i in ctl.config["instruments"]},
        )
        for row in reply["sources"]:
            row.update(
                phase_start=phase_start.isoformat(),
                phase_end=phase_end.isoformat(),
                trading_date=local.date().isoformat(),
                session="provider-day-2",
            )
            for key in ["event_time", "available_time", "ingested_at", "as_of"]:
                row[key] = (cutoff - timedelta(milliseconds=1)).isoformat()
        return reply

    original_now = ctl.guard.database_now

    def observed_now(c):
        value = original_now(c)
        before_materialization.append(value)
        return value

    monkeypatch.setattr(ctl.guard, "database_now", observed_now)
    original_sources = ctl.current_sources

    def production_sources(c):
        ctl.isolated = False
        try:
            return original_sources(c)
        finally:
            ctl.isolated = True

    monkeypatch.setattr(ctl, "current_sources", production_sources)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    errors = []

    def serve():
        try:
            conn, _ = listener.accept()
            with conn:
                assert conn.recv(1) == b"S"
                conn.sendall((json.dumps(paired(None)) + "\n").encode())
        except BaseException as exc:
            errors.append(exc)

    worker = Thread(target=serve, daemon=True)
    validate = ctl.validate_sources

    def production_validate(reply, at):
        ctl.isolated = False
        try:
            return validate(reply, at)
        finally:
            ctl.isolated = True

    monkeypatch.setattr(ctl, "validate_sources", production_validate)

    def commands():
        for phase in PHASES:
            if phase == "resume":
                seed_sources(engine, ctl)
                listener.bind(str(socket_path(ctl.root / ".runtime/maint004", ctl.pid)))
                listener.listen(1)
                worker.start()
            yield phase

    try:
        with coordination(engine) as c:
            ctl.run(c, commands())
    finally:
        listener.close()
        if worker.ident is not None:
            worker.join(timeout=3)
    assert not errors and not worker.is_alive()
    assert ctl.stage == "resumed" and not rows(engine)["control"]["paused"]
