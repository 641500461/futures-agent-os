"""Existing owner records drive installed event ingress/recovery without Bot timers."""

import json
import runpy
import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from dataclasses import replace
import pytest
from sqlalchemy import text
from futures_agent_os.agent_orchestration.internal_runtime import InternalScheduler
from futures_agent_os.agent_orchestration.v3_durable import TriggerOrigin
from futures_agent_os.agent_orchestration.arch_shadow import due_calendar_events
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move  # noqa:F401


@pytest.fixture
def setup(request):
    return request.getfixturevalue("producer_setup")


def build(value, tmp_path, *, closed=False):
    db, owner, intent, current, _ = value
    move(db, intent)
    helpers = runpy.run_path(str(Path(__file__).parents[1] / "contract/test_arch_003_experts.py"))
    fullhelpers = runpy.run_path(str(Path(__file__).parents[1] / "contract/test_arch_007_full_phase.py"))
    now = datetime.now(UTC)
    registry = helpers["registry"](tmp_path, now)
    r = json.loads(registry.path.read_text())
    r["activation"].update(account_id=str(intent.plan.account_id), decision_scope="test")
    registry.path.write_text(json.dumps(r))
    full = fullhelpers["registry"](tmp_path, now, str(intent.plan.account_id))
    start = now - timedelta(minutes=2)
    end = now + timedelta(minutes=5)
    if closed:
        start = now - timedelta(minutes=5)
        end = now - timedelta(seconds=1)
    calendar = {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 1,
        "closures": [],
        "schedules": [
            {
                "variety": "SHFE.AG",
                "trading_date": str(current[0].market.trading_date_resolution.trading_date),
                "revision_ref": "test:dated",
                "supersedes": [],
                "provenance": {
                    "source_ref": "fixture:explicit-dated-calendar",
                    "acquired_at": (now - timedelta(days=1)).isoformat(),
                },
                "sessions": [
                    {
                        "name": "DAY",
                        "phases": [{"phase": "CONTINUOUS", "starts_at": start.isoformat(), "ends_at": end.isoformat()}],
                    }
                ],
            }
        ],
    }
    path = tmp_path / "calendar.json"
    path.write_text(json.dumps(calendar))
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    transport = helpers["Transport"](candidate=False)
    scheduler = InternalScheduler(
        db,
        plan_owner=owner,
        transport=transport,
        expert_registry=registry.path,
        full_phase_registry=full,
        execution_policy={
            "mode": "DETERMINISTIC",
            "registered": True,
            "policy_ref": "fixture:registered",
            "version": 1,
        },
        calendar_path=path,
        calendar_sha256=sha,
        account_id=intent.plan.account_id,
        decision_scope="test",
        strategy_ref="strategy:test",
        instrument=intent.plan.instrument,
    )
    return scheduler, transport, now


def runs(c, account):
    return [
        dict(r)
        for r in c.execute(
            text(
                "SELECT * FROM agent_checkpoint.v3_autonomy_workflow_run WHERE trigger_payload->>'account_id'=:account AND trigger_payload->>'decision_scope'='test'"
            ),
            {"account": str(account)},
        ).mappings()
    ]


def test_actual_market_account_system_sources_cooldown_restart_dedup(setup, tmp_path):
    db, _, intent, current, _ = setup
    s, t, now = build(setup, tmp_path)
    from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
    from uuid import uuid4

    with db.begin() as c:
        OperatorPort().submit(c, "pause", "scheduler-pause:" + str(uuid4()), {})
        OperatorProcessor(constitution=current[0].constitution).process_pending(c, now=datetime.now(UTC), limit=128)
        c.execute(text("DELETE FROM fao.grok_simulation_outage"))
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_outage(started_at,ended_at,recovered_snapshot_id,reason,symbol) VALUES(:start,:end,:snapshot,'CAPTURE_UNAVAILABLE','KQ.m@SHFE.ag')"
            ),
            {
                "start": now - timedelta(seconds=3),
                "end": now - timedelta(seconds=1),
                "snapshot": current[0].market.snapshot_id.value,
            },
        )
    first = s.tick(datetime.now(UTC))
    calls = len(t.calls)
    with db.connect() as c:
        rows = runs(c, intent.plan.account_id)
        assert {r["trigger_origin"] for r in rows} == {"SCHEDULE", "MARKET", "ACCOUNT", "SYSTEM"}
        assert all(r["run_status"] in {"DEFERRED", "COMPLETED"} for r in rows)
    assert calls > 0
    s.tick(datetime.now(UTC))
    assert len(t.calls) == calls
    # Same persisted source/cooldown through another scheduler worker identity.
    s.worker = "restart-worker"
    s.tick(datetime.now(UTC))
    assert len(t.calls) == calls
    with db.connect() as c:
        assert {str(r["run_id"]) for r in runs(c, intent.plan.account_id)} == set(first)
    from arch004_market_fixture import _market
    from futures_agent_os.shared_kernel import RecordedAt

    sample = datetime.now(UTC)
    quote = _market(
        RecordedAt.from_datetime(sample - timedelta(milliseconds=1)),
        RecordedAt.from_datetime(sample),
        same_rule_as=current[0].market,
    )
    with db.begin() as c:
        setup[-1].consume_snapshot(c, quote, quote.as_of)
    s.tick(datetime.now(UTC))
    if int(sample.timestamp()) // 600 == int(current[0].market.as_of.value.timestamp()) // 600:
        assert len(t.calls) == calls
        with db.connect() as c:
            assert {str(r["run_id"]) for r in runs(c, intent.plan.account_id)} == set(first)


@pytest.mark.parametrize("closed", [True, False])
def test_heartbeat_out_of_phase_and_future_wrong_symbol_do_not_invoke_main(setup, tmp_path, closed):
    db, _, intent, current, _ = setup
    s, t, now = build(setup, tmp_path, closed=closed)
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.grok_simulation_outage"))
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_outage(started_at,reason,symbol) VALUES(:future,'CAPTURE_UNAVAILABLE','KQ.m@SHFE.ag')"
            ),
            {"future": now + timedelta(seconds=2)},
        )
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_outage(started_at,reason,symbol) VALUES(:past,'CAPTURE_UNAVAILABLE','KQ.m@SHFE.au')"
            ),
            {"past": now - timedelta(seconds=1)},
        )
    s.tick(now)
    calls = len(t.calls)
    s.tick(now)
    assert len(t.calls) == calls
    with db.connect() as c:
        origins = {r["trigger_origin"] for r in runs(c, intent.plan.account_id)}
        assert "SYSTEM" not in origins
        if closed:
            assert origins == {"SCHEDULE"} and calls == 0
        else:
            assert "MARKET" in origins and calls > 0


def test_recover_older_than_three_hours_and_pending_finalization_exact_scope(setup, tmp_path):
    db, _, intent, _, _ = setup
    s, t, now = build(setup, tmp_path, closed=True)
    base = due_calendar_events(
        s.calendar_path,
        s.calendar_sha256,
        account_id=str(intent.plan.account_id),
        decision_scope="test",
        instrument=intent.plan.instrument,
        now=now,
    )[0]
    old = replace(
        base,
        scheduled_for=now - timedelta(hours=4),
        phase_start=now - timedelta(hours=4, minutes=1),
        phase_end=now - timedelta(hours=3),
    )
    run = s.workflow.trigger(TriggerOrigin.SCHEDULE, old.key, old.payload())
    # A genuinely unfinished run beyond due_calendar_events' 3h horizon.
    with db.begin() as c:
        c.execute(
            text("UPDATE agent_checkpoint.v3_autonomy_workflow_run SET created_at=:old WHERE run_id=:id"),
            {"old": now - timedelta(hours=4), "id": run.run_id},
        )
    wrong = replace(old, decision_scope="wrong-scope")
    unrelated = s.workflow.trigger(TriggerOrigin.SCHEDULE, wrong.key, wrong.payload())
    s.tick(now)
    assert s.repo.load(run.run_id).status.value == "DEFERRED"
    assert s.repo.load(unrelated.run_id).status.value == "ACTIVE"
    with db.begin() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM agent_shadow.summary_outbox WHERE run_id=:id"), {"id": run.run_id}
            ).scalar_one()
            == 1
        )
        c.execute(text("DELETE FROM agent_shadow.summary_outbox WHERE run_id=:id"), {"id": run.run_id})
    s.tick(now)
    with db.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM agent_shadow.summary_outbox WHERE run_id=:id"), {"id": run.run_id}
            ).scalar_one()
            == 1
        )
    assert t.calls == []


def test_pinned_old_producer_run_never_upgraded_after_crash_and_generation_change(setup, tmp_path, monkeypatch):
    db, _, intent, _, _ = setup
    s, t, now = build(setup, tmp_path)
    original = s.owner._decide

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("fixture crash after durable model trace before stage artifact")

    monkeypatch.setattr(s.owner, "_decide", crash)
    s.tick(now)
    count = len(t.calls)
    with db.connect() as c:
        rows = runs(c, intent.plan.account_id)
        assert any(r["run_status"] in {"ACTIVE", "INTERRUPTED"} for r in rows)
    move(db, intent, 1, "v2")
    monkeypatch.setattr(s.owner, "_decide", original)
    with db.begin() as c:
        c.execute(
            text(
                "UPDATE agent_checkpoint.v3_autonomy_workflow_run SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE trigger_payload->>'account_id'=:account AND lease_owner IS NOT NULL"
            ),
            {"account": str(intent.plan.account_id)},
        )
    # Replay the same ingress instant. A new calendar tick can legitimately
    # start an unrelated run while the old generation is fenced.
    s.tick(now)
    assert len(t.calls) == count
    with db.connect() as c:
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM agent_shadow.artifact WHERE run_id=ANY(:ids) AND kind='OPPORTUNITY_SCAN' AND content->>'failure_code'='RESEARCH_PRODUCER_FENCED'"
                ),
                {"ids": [r["run_id"] for r in rows]},
            ).scalar_one()
            > 0
        )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_slow_event_main_does_not_block_real_position_hard_stop(setup, tmp_path):
    from threading import Event, Thread
    from arch004_market_fixture import _market, at
    import time

    db, owner, intent, current, _ = setup
    accepted = owner.submit("event-protection-before-install", intent, now=current[0].market.as_of)
    assert accepted["outcome"] == "RESOLVED"
    entry = _market(at(15), at(16), same_rule_as=current[0].market)
    assert owner.market_event(entry, now=entry.as_of)
    scheduler, transport, _ = build(setup, tmp_path)
    started = Event()
    release = Event()

    def blocked(request):
        started.set()
        release.wait(5)
        return transport(request)

    scheduler.owner.expert_coordinator.transport = blocked
    thread = Thread(target=lambda: scheduler.tick(datetime.now(UTC)), daemon=True)
    thread.start()
    try:
        assert started.wait(2)
        stop = _market(at(17), at(18), bid="5980", ask="5981", same_rule_as=current[0].market)
        began = time.monotonic()
        assert owner.market_event(stop, now=stop.as_of)
        assert time.monotonic() - began < 1
        with db.connect() as c:
            assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
    finally:
        release.set()
        thread.join(5)


def test_frozen_fresh_snapshot_recovery_after_phase_end_never_calls_main(setup, tmp_path):
    from futures_agent_os.agent_orchestration.v3_durable import StageCommand, WorkflowStage
    import time

    db, _, intent, _, _ = setup
    s, t, _ = build(setup, tmp_path)
    calendar = json.loads(s.calendar_path.read_text())
    end = datetime.now(UTC) + timedelta(seconds=1)
    calendar["schedules"][0]["sessions"][0]["phases"][0]["ends_at"] = end.isoformat()
    s.calendar_path.write_text(json.dumps(calendar))
    s.calendar_sha256 = hashlib.sha256(s.calendar_path.read_bytes()).hexdigest()
    event = due_calendar_events(
        s.calendar_path,
        s.calendar_sha256,
        account_id=str(intent.plan.account_id),
        decision_scope="test",
        instrument=intent.plan.instrument,
        now=datetime.now(UTC),
    )[0]
    run = s.workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    leased = s.repo.claim(run.run_id, "phase-snapshot", lease_seconds=600, now=datetime.now(UTC))
    result = s.owner.execute(
        StageCommand(
            run.run_id,
            WorkflowStage.SNAPSHOT,
            "phase-snapshot",
            TriggerOrigin.SCHEDULE,
            (),
            leased.fencing_token,
            leased.lease_owner,
        )
    )
    s.repo.checkpoint(leased, "phase-snapshot", WorkflowStage.SNAPSHOT, result.references, now=datetime.now(UTC))
    from futures_agent_os.agent_orchestration.v3_durable import ReferenceKind

    assert s.store.artifact(run.run_id, ReferenceKind.SNAPSHOT)["expired"] is False
    time.sleep(max(0, (end - datetime.now(UTC)).total_seconds()) + 0.02)
    finished = s.workflow.run(run.run_id, "phase-snapshot", lease_seconds=600)
    assert finished.status.value == "DEFERRED" and t.calls == []
    assert s.store.artifact(run.run_id, ReferenceKind.OPPORTUNITY_SCAN)["failure_code"] == "RESEARCH_PHASE_CLOSED"


@pytest.mark.parametrize(
    "wall_clock,owner_available,expected_day",
    [
        ("2026-12-15T15:57:00+00:00", "2026-12-15T15:57:00+00:00", "2026-12-15"),
        ("2026-12-15T16:00:00+00:00", "2026-12-15T16:00:00+00:00", "2026-12-16"),
        # Frozen owner facts win even if build starts on the other local date.
        ("2026-12-15T16:00:01+00:00", "2026-12-15T15:59:59+00:00", "2026-12-15"),
    ],
)
def test_offline_calendar_matches_frozen_owner_date_across_midnight(
    monkeypatch, tmp_path, wall_clock, owner_available, expected_day
):
    """No DB: exercise build with the real synthetic market date and stub I/O."""
    from types import SimpleNamespace
    from arch004_market_fixture import _market
    from futures_agent_os.shared_kernel import RecordedAt

    clock = datetime.fromisoformat(wall_clock)
    available = datetime.fromisoformat(owner_available)
    market = _market(
        RecordedAt.from_datetime(available),
        RecordedAt.from_datetime(available),
    )
    assert str(market.trading_date_resolution.trading_date) == expected_day

    class FrozenClock:
        @staticmethod
        def now(tz):
            return clock.astimezone(tz)

    def fake_registry(folder, now, *args):
        path = folder / ("full-registry.json" if args else "expert-registry.json")
        path.write_text(json.dumps({"activation": {}}))
        return path if args else SimpleNamespace(path=path)

    monkeypatch.setitem(globals(), "datetime", FrozenClock)
    monkeypatch.setitem(globals(), "move", lambda *args: None)
    monkeypatch.setitem(globals(), "InternalScheduler", lambda *args, **kwargs: SimpleNamespace(**kwargs))
    monkeypatch.setattr(
        runpy,
        "run_path",
        lambda path: {"registry": fake_registry, "Transport": lambda **kwargs: SimpleNamespace(calls=[])},
    )
    intent = SimpleNamespace(plan=SimpleNamespace(account_id="synthetic-account", instrument="SHFE.ag2612"))
    current = [SimpleNamespace(market=market)]
    scheduler, _, returned_now = build((object(), object(), intent, current, object()), tmp_path)
    calendar = json.loads(scheduler.calendar_path.read_text())
    assert calendar["schedules"][0]["trading_date"] == expected_day
    assert returned_now == clock
