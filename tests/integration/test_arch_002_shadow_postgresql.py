"""ARCH-002 isolated PostgreSQL shadow recovery and source-read evidence.

Only run with FAO_DATABASE_URL naming a dedicated arch002_shadow database.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_shadow import (
    CalendarEvent,
    EventCooldownSuppressed,
    MainProfile,
    ShadowOwner,
    ShadowStore,
    SourceQuoteReader,
    build_shadow_workflow,
)
from futures_agent_os.agent_orchestration.arch_shadow_events import ShadowSourceEvent, SourceEventReader
from futures_agent_os.agent_orchestration.v3_durable import (
    PostgresAutonomyWorkflowRepository,
    ReferenceKind,
    StageCommand,
    TriggerOrigin,
    WorkflowRunStatus,
    WorkflowStage,
)

DATABASE_URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not any(marker in DATABASE_URL for marker in ("arch002_shadow", "arch002_review")),
    reason="requires dedicated arch002 shadow or review PostgreSQL database",
)
SHANGHAI = ZoneInfo("Asia/Shanghai")


def _profile() -> MainProfile:
    # This exact fake transport/binary is confined to the isolated test DB.
    return MainProfile(f"test-main-{uuid4()}", 1, "codex_app_server", "test-model", "low", 30, 10_000, "/bin/echo")


def _event(now: datetime) -> CalendarEvent:
    local = now.astimezone(SHANGHAI)
    return CalendarEvent(
        f"test-account-{uuid4()}",
        "shadow-research",
        f"SHFE.AG{uuid4().hex[:6].upper()}",
        local.date().isoformat(),
        "a" * 64,
        1,
        "NIGHT",
        local - timedelta(minutes=2),
        local + timedelta(hours=1),
        local - timedelta(minutes=1),
        "test-explicit-calendar",
    )


class FakeSource:
    def read(self, event: CalendarEvent, now: datetime) -> dict[str, object]:
        return {
            "quote_records": [
                {
                    "snapshot_id": "market_snapshot_test",
                    "snapshot_sha256": "b" * 64,
                    "as_of": now.isoformat(),
                    "bid_price": "100",
                    "ask_price": "101",
                }
            ],
            "source": "isolated_test_quote",
            "quality_level": "Q4_EXECUTION",
            "purpose": "RESEARCH",
            "execution_authority": False,
        }


class FakeTransport:
    def __init__(self, model: str = "test-model") -> None:
        self.model = model
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        return {
            "status": "completed",
            "timed_out": False,
            "model": self.model,
            "model_provider": "openai",
            "reasoning_effort": "low",
            "provider_response_observed": True,
            "reroutes": [],
            "dynamic_calls": [],
            "server_requests": [],
            "item_types": ["agentMessage"],
            "final_texts": [
                json.dumps(
                    {
                        "decision": "NO_TRADE",
                        "summary": "No confirmed opportunity",
                        "evidence_refs": ["market_snapshot_test"],
                    }
                )
            ],
            "usage": {
                "inputTokens": 80,
                "outputTokens": 20,
                "totalTokens": 100,
                "cachedInputTokens": 0,
                "cacheWriteInputTokens": 0,
                "reasoningOutputTokens": 0,
            },
        }


def _qualified(
    engine, event: CalendarEvent, now: datetime, transport: FakeTransport
) -> tuple[ShadowStore, MainProfile]:
    store = ShadowStore(engine)
    profile = _profile()
    context = {
        **event.payload(),
        **FakeSource().read(event, now),
        "snapshot_at": now.isoformat(),
        "expired": False,
        "max_quote_age_seconds": 30,
    }
    receipt = store.qualify(profile, context, transport, now)
    assert receipt["decision"] == "NO_TRADE"
    store.activate(
        profile,
        account_id=event.account_id,
        decision_scope=event.decision_scope,
        active_from=now - timedelta(minutes=1),
        active_until=now + timedelta(hours=1),
    )
    return store, profile


def test_calendar_event_drives_one_main_result_and_schema_export() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    transport = FakeTransport()
    store, _ = _qualified(engine, event, now, transport)
    repo = PostgresAutonomyWorkflowRepository(engine)
    owner = ShadowOwner(repo, store, FakeSource(), transport)
    workflow = build_shadow_workflow(repo, owner)
    created = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    completed = workflow.run(created.run_id, f"worker-{uuid4()}", lease_seconds=90)
    assert completed.status is WorkflowRunStatus.COMPLETED
    assert completed.stage is WorkflowStage.OPPORTUNITY_SCAN
    assert transport.calls == 2  # one qualification, one autonomous Main call
    store.finalize(completed)
    assert workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload()).run_id == completed.run_id
    assert workflow.run(created.run_id, f"worker-{uuid4()}").status is WorkflowRunStatus.COMPLETED
    assert transport.calls == 2
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM agent_shadow.summary_outbox WHERE run_id=:run"), {"run": created.run_id}
            ).scalar_one()
            == 1
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM agent_shadow.artifact WHERE run_id=:run"), {"run": created.run_id}
            ).scalar_one()
            == 2
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    record = store.shadow_decision(completed)
    schema = json.load(open("schemas/architecture-restoration-v1.json", encoding="utf-8"))
    Draft202012Validator(schema).validate(record)
    assert record["side_effects"] == []
    engine.dispose()


def test_crash_after_main_result_reuses_artifact_without_second_call() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    transport = FakeTransport()
    store, _ = _qualified(engine, event, now, transport)
    repo = PostgresAutonomyWorkflowRepository(engine)
    owner = ShadowOwner(repo, store, FakeSource(), transport)

    class CrashOnce:
        def __init__(self) -> None:
            self.crashed = False

        def execute(self, command):
            result = owner.execute(command)
            if command.stage is WorkflowStage.OPPORTUNITY_SCAN and not self.crashed:
                self.crashed = True
                raise ConnectionError("worker lost after immutable result committed")
            return result

        def revalidate(self, *args, **kwargs):
            return owner.revalidate(*args, **kwargs)

        def terminal_status(self, run):
            return owner.terminal_status(run)

    crashing = CrashOnce()
    workflow = build_shadow_workflow(repo, crashing)
    created = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    first = workflow.run(created.run_id, f"worker-{uuid4()}", lease_seconds=90)
    assert first.status is WorkflowRunStatus.INTERRUPTED
    assert first.stage is WorkflowStage.SNAPSHOT
    with pytest.raises(ValueError, match="terminal"):
        store.shadow_decision(first)
    recovered = build_shadow_workflow(repo, owner).run(created.run_id, f"worker-{uuid4()}", lease_seconds=90)
    assert recovered.status is WorkflowRunStatus.COMPLETED
    store.finalize(recovered)
    assert transport.calls == 2
    engine.dispose()


def test_restart_finalizes_terminal_result_once_after_outbox_gap() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    transport = FakeTransport()
    store, _ = _qualified(engine, event, now, transport)
    repo = PostgresAutonomyWorkflowRepository(engine)
    workflow = build_shadow_workflow(repo, ShadowOwner(repo, store, FakeSource(), transport))
    created = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    result = workflow.run(created.run_id, f"worker-{uuid4()}", lease_seconds=90)
    assert result.status is WorkflowRunStatus.COMPLETED
    assert created.run_id in store.pending_finalizations()
    store.finalize(repo.load(created.run_id))
    store.finalize(repo.load(created.run_id))
    assert created.run_id not in store.pending_finalizations()
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM agent_shadow.summary_outbox WHERE run_id=:run"), {"run": created.run_id}
            ).scalar_one()
            == 1
        )
    engine.dispose()


def test_same_profile_reactivation_during_main_call_defers_old_binding() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    transport = FakeTransport()
    store, profile = _qualified(engine, event, now, transport)

    class RebindDuringCall:
        def __call__(self, request):
            store.activate(
                profile,
                account_id=event.account_id,
                decision_scope=event.decision_scope,
                active_from=datetime.now(UTC) - timedelta(seconds=1),
                active_until=datetime.now(UTC) + timedelta(hours=1),
            )
            return transport(request)

    repo = PostgresAutonomyWorkflowRepository(engine)
    workflow = build_shadow_workflow(repo, ShadowOwner(repo, store, FakeSource(), RebindDuringCall()))
    created = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    result = workflow.run(created.run_id, f"worker-{uuid4()}", lease_seconds=90)
    assert result.status is WorkflowRunStatus.DEFERRED
    artifact = store.artifact(created.run_id, ReferenceKind.OPPORTUNITY_SCAN)
    assert artifact["failure_code"] == "PROFILE_CHANGED"
    assert artifact["activation_binding_id"].endswith(":v1")
    assert store.active_binding(event.account_id, event.decision_scope, datetime.now(UTC))[1].endswith(":v2")
    store.finalize(result)
    engine.dispose()


def test_expired_writer_cannot_commit_result_after_lease_reclaim() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    repo = PostgresAutonomyWorkflowRepository(engine)
    store = ShadowStore(engine)
    run = repo.create(TriggerOrigin.SCHEDULE, event.key, event.payload())
    first = repo.claim(run.run_id, "worker-a", lease_seconds=30, now=now)
    stale = StageCommand(
        run.run_id, WorkflowStage.SNAPSHOT, "snapshot", TriggerOrigin.SCHEDULE, (), first.fencing_token, "worker-a"
    )
    with engine.begin() as connection:
        connection.execute(
            text("""UPDATE agent_checkpoint.v3_autonomy_workflow_run
            SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE run_id=:run"""),
            {"run": run.run_id},
        )
    with pytest.raises(RuntimeError, match="stale or expired"):
        store.put_artifact(stale, ReferenceKind.SNAPSHOT, {"source": "stale"})
    second = repo.claim(run.run_id, "worker-b", lease_seconds=30, now=datetime.now(UTC))
    current = StageCommand(
        run.run_id, WorkflowStage.SNAPSHOT, "snapshot", TriggerOrigin.SCHEDULE, (), second.fencing_token, "worker-b"
    )
    store.put_artifact(current, ReferenceKind.SNAPSHOT, {"source": "current"})
    assert store.artifact(run.run_id, ReferenceKind.SNAPSHOT) == {"source": "current"}
    engine.dispose()


def test_source_reader_excludes_future_unprocessed_quotes() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    current_id, future_id = uuid4(), uuid4()
    with engine.begin() as connection:
        for snapshot_id, when in ((current_id, now - timedelta(seconds=2)), (future_id, now + timedelta(minutes=1))):
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_market_event
                (snapshot_id,snapshot_sha256,observation_id,observation_sha256,instrument,
                 event_time,available_time,processed_at,source_ref,status,reason)
                VALUES (:id,:sha,:observation,:sha,:instrument,:when,:when,:when,'isolated-test','CONSUMED','test')"""),
                {
                    "id": snapshot_id,
                    "sha": "c" * 64,
                    "observation": uuid4(),
                    "instrument": event.instrument,
                    "when": when,
                },
            )
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_market_mark
                (snapshot_id,instrument,trading_date,as_of,bid_price,ask_price)
                VALUES (:id,:instrument,:day,:when,100,101)"""),
                {"id": snapshot_id, "instrument": event.instrument, "day": event.trading_date, "when": when},
            )
    facts = SourceQuoteReader(engine).read(event, now)
    assert [row["snapshot_id"] for row in facts["quote_records"]] == [f"market_snapshot_{current_id}"]
    assert facts["quote_records"][0]["snapshot_sha256"] == "c" * 64
    engine.dispose()


def test_market_source_event_drives_one_bounded_shadow_workflow() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    base = _event(now)
    transport = FakeTransport()
    store, _ = _qualified(engine, base, now, transport)
    repo = PostgresAutonomyWorkflowRepository(engine)
    workflow = build_shadow_workflow(repo, ShadowOwner(repo, store, FakeSource(), transport))
    market = ShadowSourceEvent(
        TriggerOrigin.MARKET, f"market_snapshot_{uuid4()}", now - timedelta(seconds=1), {"snapshot_sha256": "b" * 64}
    )
    run = store.enqueue_source_event(
        repo,
        origin=market.origin,
        key=market.key(base),
        payload=market.payload(base),
        cooldown_key=market.cooldown_key(base),
        source_event_ref=market.source_ref,
    )
    completed = workflow.run(run.run_id, f"worker-{uuid4()}", lease_seconds=90)
    assert completed.status is WorkflowRunStatus.COMPLETED
    store.finalize(completed)
    assert transport.calls == 2
    assert store.shadow_decision(completed)["trigger"]["origin"] == "MARKET"
    assert (
        store.enqueue_source_event(
            repo,
            origin=market.origin,
            key=market.key(base),
            payload=market.payload(base),
            cooldown_key=market.cooldown_key(base),
            source_event_ref=market.source_ref,
        ).run_id
        == run.run_id
    )
    competing = ShadowSourceEvent(
        TriggerOrigin.MARKET, f"market_snapshot_{uuid4()}", market.observed_at, {"snapshot_sha256": "c" * 64}
    )
    with pytest.raises(EventCooldownSuppressed):
        store.enqueue_source_event(
            repo,
            origin=competing.origin,
            key=competing.key(base),
            payload=competing.payload(base),
            cooldown_key=competing.cooldown_key(base),
            source_event_ref=competing.source_ref,
        )
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM agent_shadow.event_cooldown WHERE cooldown_key=:key"),
                {"key": market.cooldown_key(base)},
            ).scalar_one()
            == 1
        )
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM agent_checkpoint.v3_autonomy_workflow_run WHERE trigger_idempotency_key=:key"
                ),
                {"key": competing.key(base)},
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM agent_shadow.summary_outbox WHERE run_id=:run"), {"run": run.run_id}
            ).scalar_one()
            == 1
        )
    engine.dispose()


def test_concurrent_source_events_reserve_only_one_bucket() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    base = _event(now)
    repo = PostgresAutonomyWorkflowRepository(engine)
    store = ShadowStore(engine)
    sources = [
        ShadowSourceEvent(TriggerOrigin.SYSTEM, f"outage-{uuid4()}", now, {"state": "STARTED"}) for _ in range(2)
    ]

    def enqueue(source: ShadowSourceEvent):
        try:
            return store.enqueue_source_event(
                repo,
                origin=source.origin,
                key=source.key(base),
                payload=source.payload(base),
                cooldown_key=source.cooldown_key(base),
                source_event_ref=source.source_ref,
            ).run_id
        except EventCooldownSuppressed:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(enqueue, sources))
    assert sum(result is not None for result in outcomes) == 1
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM agent_shadow.event_cooldown WHERE cooldown_key=:key"),
                {"key": sources[0].cooldown_key(base)},
            ).scalar_one()
            == 1
        )
    engine.dispose()


def test_source_event_reader_market_account_and_explicit_system_alias_are_pit() -> None:
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    instrument = f"SHFE.AG{uuid4().hex[:6].upper()}"
    account_id, snapshot_id = uuid4(), uuid4()
    source_alias = f"KQ.m@SHFE.ag-test-{uuid4().hex}"
    with engine.begin() as connection:
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_market_event
            (snapshot_id,snapshot_sha256,observation_id,observation_sha256,instrument,
             event_time,available_time,processed_at,source_ref,status,reason)
            VALUES (:id,:sha,:observation,:sha,:instrument,:when,:when,:when,
                    'isolated-event-reader','CONSUMED','test')"""),
            {
                "id": snapshot_id,
                "sha": "a" * 64,
                "observation": uuid4(),
                "instrument": instrument,
                "when": now - timedelta(seconds=2),
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_account
            (singleton,account_id,initial_cash,cash,config,config_sha256,created_at,updated_at)
            VALUES (TRUE,:account,100000,100000,'{}','test',:now,:now)
            ON CONFLICT (singleton) DO UPDATE SET account_id=EXCLUDED.account_id,
            updated_at=EXCLUDED.updated_at"""),
            {"account": account_id, "now": now},
        )
        connection.execute(
            text("""INSERT INTO fao.grok_operator_control
            (singleton,paused,updated_at,request_id) VALUES (TRUE,TRUE,:when,:request)
            ON CONFLICT (singleton) DO UPDATE SET paused=EXCLUDED.paused,
            updated_at=EXCLUDED.updated_at,request_id=EXCLUDED.request_id"""),
            {
                "when": now - timedelta(seconds=2),
                "request": f"test-{uuid4()}",
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_outage
            (started_at,ended_at,symbol,reason,recovered_snapshot_id)
            VALUES (:start,:end,:symbol,'SERVICE_RESTART_GAP',:snapshot)"""),
            {
                "start": now - timedelta(seconds=4),
                "end": now - timedelta(seconds=2),
                "symbol": source_alias,
                "snapshot": snapshot_id,
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_outage
            (started_at,ended_at,symbol,reason,recovered_snapshot_id)
            VALUES (:start,:end,:symbol,'SERVICE_RESTART_GAP',:snapshot)"""),
            {
                "start": now - timedelta(seconds=1),
                "end": now + timedelta(minutes=1),
                "symbol": source_alias,
                "snapshot": uuid4(),
            },
        )
    reader = SourceEventReader(engine)
    visible = reader.recent(instrument=instrument, account_id=str(account_id), now=now, system_symbol=source_alias)
    assert {item.origin for item in visible} == {
        TriggerOrigin.MARKET,
        TriggerOrigin.ACCOUNT,
        TriggerOrigin.SYSTEM,
    }
    assert next(item for item in visible if item.origin is TriggerOrigin.MARKET).facts["snapshot_sha256"] == "a" * 64
    system = next(item for item in visible if item.origin is TriggerOrigin.SYSTEM)
    assert system.facts["ended_at"] == (now - timedelta(seconds=2)).isoformat()
    assert system.observed_at <= now
    assert TriggerOrigin.SYSTEM not in {
        item.origin
        for item in reader.recent(
            instrument=instrument,
            account_id=str(account_id),
            now=now,
        )
    }
    engine.dispose()
