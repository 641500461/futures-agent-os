"""Independent installed event admission/recovery probes; synthetic model only."""

import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_arch_007_scheduler_events_postgresql import build  # noqa: E402
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move  # noqa: E402,F401
from futures_agent_os.agent_orchestration.arch_shadow import due_calendar_events  # noqa: E402
from futures_agent_os.agent_orchestration.v3_durable import TriggerOrigin  # noqa: E402
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor  # noqa: E402


def test_scope_filters_precede_limit_for_recovery_and_finalization(request, tmp_path):
    value = request.getfixturevalue("producer_setup")
    db, _, intent, _, _ = value
    scheduler, transport, now = build(value, tmp_path)
    ids = []
    for i in range(129):
        ids.append(
            scheduler.repo.create(
                TriggerOrigin.SCHEDULE,
                "arch002:foreign-review:" + uuid4().hex,
                {"account_id": str(intent.plan.account_id), "decision_scope": "foreign-scope", "fixture_index": i},
            ).run_id
        )
    own = scheduler.repo.create(
        TriggerOrigin.SCHEDULE,
        "arch002:own-review:" + uuid4().hex,
        {"account_id": str(intent.plan.account_id), "decision_scope": "independent-pagination-target"},
    )
    assert scheduler.store.recoverable_runs(
        limit=1, account_id=str(intent.plan.account_id), decision_scope="independent-pagination-target"
    ) == (own.run_id,)
    with db.begin() as c:
        c.execute(
            text(
                "UPDATE agent_checkpoint.v3_autonomy_workflow_run SET run_status='DEFERRED',current_stage='OPPORTUNITY_SCAN' WHERE run_id=ANY(:ids)"
            ),
            {"ids": ids + [own.run_id]},
        )
    assert scheduler.store.pending_finalizations(
        limit=1, account_id=str(intent.plan.account_id), decision_scope="independent-pagination-target"
    ) == (own.run_id,)
    assert transport.calls == []


def test_all_persisted_source_ingress_precedes_first_model_call(request, tmp_path):
    value = request.getfixturevalue("producer_setup")
    db, _, intent, current, _ = value
    scheduler, transport, _ = build(value, tmp_path)
    with db.begin() as c:
        OperatorPort().submit(c, "pause", "independent-ingress:" + uuid4().hex, {})
        OperatorProcessor(constitution=current[0].constitution).process_pending(c, now=datetime.now(UTC), limit=128)
        c.execute(text("DELETE FROM fao.grok_simulation_outage"))
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_outage(started_at,ended_at,recovered_snapshot_id,reason,symbol) VALUES(clock_timestamp()-interval '2 seconds',clock_timestamp()-interval '1 second',:snapshot,'CAPTURE_UNAVAILABLE','KQ.m@SHFE.ag')"
            ),
            {"snapshot": current[0].market.snapshot_id.value},
        )
    observations = []

    def inspect_then_fixture(request):
        with db.connect() as c:
            origins = set(
                c.execute(
                    text(
                        "SELECT trigger_origin FROM agent_checkpoint.v3_autonomy_workflow_run WHERE trigger_payload->>'account_id'=:account AND trigger_payload->>'decision_scope'='test'"
                    ),
                    {"account": str(intent.plan.account_id)},
                ).scalars()
            )
        observations.append(origins)
        assert origins == {"MARKET", "ACCOUNT", "SYSTEM", "SCHEDULE"}
        return transport(request)

    scheduler.owner.expert_coordinator.transport = inspect_then_fixture
    scheduler.tick(datetime.now(UTC))
    assert observations


def test_unpinned_pre_generation_run_defers_without_first_model_call(request, tmp_path):
    value = request.getfixturevalue("producer_setup")
    db, _, intent, _, _ = value
    scheduler, transport, now = build(value, tmp_path)
    base = due_calendar_events(
        scheduler.calendar_path,
        scheduler.calendar_sha256,
        account_id=str(intent.plan.account_id),
        decision_scope="test",
        instrument=intent.plan.instrument,
        now=now,
    )[-1]
    old = scheduler.workflow.trigger(TriggerOrigin.SCHEDULE, base.key, base.payload())
    move(db, intent, 1, "next-generation")
    result = scheduler.workflow.run(old.run_id, scheduler.worker, lease_seconds=600)
    assert result.status.value in {"COMPLETED", "DEFERRED"}
    assert transport.calls == []
    with db.connect() as c:
        artifact = c.execute(
            text("SELECT content FROM agent_shadow.artifact WHERE run_id=:id AND kind='OPPORTUNITY_SCAN'"),
            {"id": old.run_id},
        ).scalar_one()
        assert artifact["failure_code"] == "RESEARCH_PRODUCER_FENCED"
        assert (
            c.execute(
                text("SELECT count(*) FROM agent_shadow.expert_trace WHERE run_id=:id"), {"id": old.run_id}
            ).scalar_one()
            == 0
        )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_transition_between_binding_read_and_pin_cannot_mix_old_timestamp_new_claim(request, tmp_path, monkeypatch):
    import futures_agent_os.agent_orchestration.internal_runtime as internal

    value = request.getfixturevalue("producer_setup")
    db, _, intent, _, _ = value
    scheduler, _, now = build(value, tmp_path)
    base = due_calendar_events(
        scheduler.calendar_path,
        scheduler.calendar_sha256,
        account_id=str(intent.plan.account_id),
        decision_scope="test",
        instrument=intent.plan.instrument,
        now=now,
    )[-1]
    old = scheduler.workflow.trigger(TriggerOrigin.SCHEDULE, base.key, base.payload())
    read_binding = internal.binding_for_strategy
    observed = []

    def read_then_handoff(c, account, strategy):
        row = read_binding(c, account, strategy)
        if not observed:
            observed.append(row["generation"])
            move(db, intent, 1, "next-generation")
        return row

    monkeypatch.setattr(internal, "binding_for_strategy", read_then_handoff)
    result = scheduler.workflow.run(old.run_id, scheduler.worker, lease_seconds=600)
    assert result.status.value in {"COMPLETED", "DEFERRED"}
    with db.connect() as c:
        pin = c.execute(
            text(
                "SELECT content FROM agent_shadow.expert_trace WHERE run_id=:id AND task_key='arch007:producer-claim'"
            ),
            {"id": old.run_id},
        ).scalar_one()
        current = c.execute(
            text("SELECT generation FROM fao.arch_producer_binding WHERE account_id=:id"),
            {"id": intent.plan.account_id.value},
        ).scalar_one()
        assert observed == [1] and current == 2
        assert pin["producer_claim"]["generation"] == 1
        assert pin["producer_claim"]["config_version"] == "v1"
        artifact = c.execute(
            text("SELECT content FROM agent_shadow.artifact WHERE run_id=:id AND kind='OPPORTUNITY_SCAN'"),
            {"id": old.run_id},
        ).scalar_one()
        assert artifact["producer_claim"]["generation"] == 1
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    rejected = value[1].submit(
        "independent-event-race-old-pin",
        intent,
        now=value[3][0].market.as_of,
        producer_claim=pin["producer_claim"],
    )
    assert rejected["outcome"] == "REJECT" and "PRODUCER_FENCE_STALE" in rejected["reason"]
