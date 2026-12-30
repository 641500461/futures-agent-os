"""Actual canonical owner/learning sources through durable Grok pull transport.

These tests use synthetic market and explicit fixture experiment. A separately
recorded dedicated Bot dialogue verifies the real local CLI transport.
"""

from __future__ import annotations
import json
import os
from datetime import UTC, datetime, timedelta
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4
import pytest
from sqlalchemy import text
from futures_agent_os.channel_gateway.grok_pull import GrokBinding, GrokPullBridge, digest
from futures_agent_os.channel_gateway.grok_sources import sync, sources, resolve, report
from futures_agent_os.channel_gateway.grok_inbound import GrokInboundWorker
from futures_agent_os.channel_gateway.contracts import OutboundNotification
from futures_agent_os.adapters.grok_operator import OperatorProcessor
from futures_agent_os.learning_review.arch_learning import LearningWorker
from test_arch_004_plan_owner_postgresql import setup as canonical_setup, simulation_db  # noqa: F401
from test_arch_005_learning_postgresql import FixtureExperiment
from arch004_market_fixture import _market, at

pytestmark = pytest.mark.skipif(not os.environ.get("FAO_DATABASE_URL"), reason="isolated ARCH006 PostgreSQL required")


@pytest.fixture
def channel(request):
    from sqlalchemy.engine import make_url

    if not (make_url(os.environ.get("FAO_DATABASE_URL", "postgresql://invalid/invalid")).database or "").startswith(
        "fao_arch006_"
    ):
        pytest.skip("requires explicitly isolated ARCH006 database before fixture writes")
    db, runtime, intent, current, sim = request.getfixturevalue("canonical_setup")
    if not db.url.database.startswith("fao_arch006_"):
        pytest.skip("requires explicitly isolated ARCH006 database")
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.grok_operator_outbox"))
        c.execute(text("DELETE FROM fao.grok_operator_task"))
        c.execute(text("DELETE FROM fao.grok_operator_command"))
        c.execute(text("DELETE FROM fao.grok_channel_receipt"))
        c.execute(text("DELETE FROM fao.outbox_delivery_attempt"))
        c.execute(text("DELETE FROM fao.outbox"))
        c.execute(text("DELETE FROM fao.task_lease"))
        c.execute(text("DELETE FROM fao.inbox"))
        c.execute(text("DELETE FROM fao.agent_task"))
        c.execute(text("DELETE FROM agent_shadow.learning_work"))
        c.execute(text("DELETE FROM fao.arch_learning_result"))
        c.execute(text("DELETE FROM fao.arch_learning_freeze"))
        c.execute(text("DELETE FROM fao.arch_learning_episode"))
    binding = GrokBinding(str(intent.plan.account_id.value), "channel-research", ("strategy:test",), "futures-agent-os")
    bridge = GrokPullBridge(db, binding)
    bridge.register()
    yield db, runtime, intent, current, sim, bridge
    with db.begin() as c:
        c.execute(
            text(
                "UPDATE fao.grok_operator_control SET stop_token=NULL,stop_requested_at=NULL,stop_ack_token=NULL,stop_ack_at=NULL WHERE singleton"
            )
        )


def _sync(channel):
    db, *_, bridge = channel
    with db.begin() as c:
        return sync(c, bridge.store, bridge.binding)


def _trade(channel, close=True):
    db, runtime, intent, current, sim, bridge = channel
    result = runtime.submit("arch006-plan", intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED", result
    opening = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(opening, now=opening.as_of)) == 1
    if close:
        closing = _market(at(17), at(18), bid="5988", ask="5990", same_rule_as=opening)
        assert len(runtime.market_event(closing, now=closing.as_of)) == 1
    return opening


def _ack(bridge, item, **changes):
    payload = {
        "outbox_id": UUID(item["outbox_id"]),
        "attempt_number": item["attempt_number"],
        "worker_id": item["worker_id"],
        "content_sha256": item["content_sha256"],
        "receipt_ref": "grok-bot-read:" + item["outbox_id"],
    }
    return bridge.acknowledge(**(payload | changes))


def test_actual_plan_fill_ledger_source_and_pull_receipt_are_distinct_from_human_read(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    assert _sync(channel) == 3 and _sync(channel) == 0
    assert {item["delivery_level"] for item in bridge.status()} == {"RECORDED"}
    pulled = bridge.pull(worker_id="bot-session-1", limit=10)
    assert len(pulled) == 3 and all(i["delivery_level"] == "ATTEMPTED" for i in pulled)
    for item in pulled:
        assert _ack(bridge, item) and _ack(bridge, item)
    assert bridge.pull(worker_id="bot-session-1") == []
    assert all(i["delivery_level"] == "SENT" and not i["provider_ack"] and not i["user_read"] for i in bridge.status())
    with db.connect() as c:
        answer = resolve(c, bridge.binding, "arch-intent:arch006-plan")
        assert answer["status"] == "FOUND" and answer["facts"]["requested"]["plan"]["quantity"] == "4"
        assert answer["facts"]["resolved"]["quantity"] == "1"
        assert any(
            item["kind"] == "EXIT_FILL" and len(item["facts"]["ledger"]) == 2 for item in sources(c, bridge.binding)
        )
    evidence = os.environ.get("FAO_ARCH006_EVIDENCE_DIR")
    if evidence:
        from pathlib import Path
        from futures_agent_os.learning_review.arch_learning import normalized

        target = Path(evidence)
        target.mkdir(parents=True, exist_ok=True)
        with db.connect() as c:
            receipts = [dict(row) for row in c.execute(text("SELECT * FROM fao.grok_channel_receipt")).mappings()]
            observed = sources(c, bridge.binding)
        (target / "mechanism-channel-chain.json").write_text(
            json.dumps(
                normalized(
                    {
                        "scope": "ISOLATED_SYNTHETIC_OWNER_AND_SIMULATED_BOT_ACK_TEST_ONLY_NOT_REAL_CHANNEL_PROOF",
                        "source_refs": [row["source_ref"] for row in observed],
                        "sources": observed,
                        "claimed_manifests": pulled,
                        "delivery_records": bridge.status(),
                        "receipts": receipts,
                    }
                ),
                indent=2,
                ensure_ascii=False,
            )
            + "\n"
        )
    assert sim is not None


def test_ack_fencing_priority_conversation_bot_scope_and_reconnect(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    _sync(channel)
    with db.begin() as c:
        # Same source owners, explicit risk incident transport test; no business writes.
        bridge.store.enqueue_notification(
            OutboundNotification(
                "grok",
                bridge.binding.conversation_id,
                "CRITICAL",
                "isolated notification delivery incident",
                "priority-critical",
                {"binding_key": bridge.binding.key},
            ),
            connection=c,
        )
    first = bridge.pull(worker_id="same-worker", limit=1)[0]
    assert first["severity"] == "CRITICAL"
    assert not _ack(bridge, first, content_sha256="0" * 64)
    foreign = GrokPullBridge(db, replace(bridge.binding, bot_id=str(uuid4())))
    assert foreign.pull(worker_id="other") == [] and not _ack(foreign, first)
    with db.begin() as c:
        c.execute(
            text("UPDATE fao.outbox SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE outbox_id=:id"),
            {"id": UUID(first["outbox_id"])},
        )
    assert not _ack(bridge, first)
    second = bridge.pull(worker_id="same-worker", limit=1)[0]
    assert second["outbox_id"] == first["outbox_id"] and second["attempt_number"] == first["attempt_number"] + 1
    assert not _ack(bridge, first) and _ack(bridge, second)


def test_inbound_why_idempotency_and_owner_pause_resume_guard(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    now = datetime.now(UTC)
    args = {
        "event_id": "grok-why-1",
        "kind": "WHY",
        "payload": {"source_ref": "arch-intent:arch006-plan", "text": "why"},
        "occurred_at": now,
    }
    assert bridge.ingest(**args)["accepted"] and bridge.ingest(**args)["duplicate"]
    with pytest.raises(ValueError, match="conflicting replay"):
        bridge.ingest(**(args | {"payload": {"source_ref": "other"}}))
    worker = GrokInboundWorker(bridge)
    assert worker.run_once() == 1 and worker.run_once() == 0
    bridge.ingest(event_id="pause-1", kind="PAUSE", payload={"user_authorized": True}, occurred_at=now)
    assert worker.run_once() == 1
    with db.begin() as c:
        assert not c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()
        assert OperatorProcessor().process_pending(c) == 1
        assert c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()
        c.execute(
            text(
                "UPDATE fao.grok_operator_control SET stop_token=:token,stop_requested_at=clock_timestamp() WHERE singleton"
            ),
            {"token": uuid4()},
        )
    bridge.ingest(event_id="resume-1", kind="RESUME", payload={"user_authorized": True}, occurred_at=now)
    assert worker.run_once() == 1
    with db.begin() as c:
        OperatorProcessor().process_pending(c)
        assert c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.grok_operator_command WHERE error_code='SERVICE_STOP_IN_PROGRESS'")
            ).scalar_one()
            == 1
        )
    assert _sync(channel) >= 2


def test_bot_disconnected_does_not_block_canonical_protection_and_learning_then_reconnect(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    worker = LearningWorker(db, FixtureExperiment(), clock=lambda: at(30).value)
    assert worker.discover() == 1
    for _ in range(3):
        assert worker.step() is not None
    # The fixture registered learning scope is test-research; explicit binding matches it.
    bridge = GrokPullBridge(db, replace(bridge.binding, decision_scope="test-research"))
    with db.begin() as c:
        assert sync(c, bridge.store, bridge.binding) == 5
        assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0
        result = c.execute(text("SELECT result_ref FROM fao.arch_learning_result")).scalar_one()
        assert result
    assert len(bridge.pull(worker_id="reconnected-bot", limit=10)) == 5


def test_wrong_account_scope_reference_never_falls_back(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    with db.connect() as c:
        assert (
            resolve(c, replace(bridge.binding, account_id="another-readonly-account"), "arch-intent:arch006-plan")[
                "status"
            ]
            == "NOT_FOUND"
        )
        assert (
            resolve(c, replace(bridge.binding, strategies=("strategy:other",)), "arch-intent:arch006-plan")["status"]
            == "NOT_FOUND"
        )
        assert resolve(c, bridge.binding, "arch-intent:missing")["status"] == "NOT_FOUND"


def test_parallel_poll_has_one_lease_per_notification(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    _sync(channel)
    with ThreadPoolExecutor(max_workers=4) as executor:
        pulled = list(executor.map(lambda n: bridge.pull(worker_id=f"bot-{n}", limit=1), range(4)))
    ids = [row["outbox_id"] for items in pulled for row in items]
    assert len(ids) == len(set(ids)) == 3


def _summaries(db, binding, rows):
    records = []
    for decision, day in rows:
        run = uuid4()
        payload = {
            "account_id": binding.account_id,
            "decision_scope": binding.decision_scope,
            "trading_date": day,
            "fixture": "SYNTHETIC_NO_MODEL_CALL",
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        records.append(
            {
                "id": run,
                "key": "arch006-synthetic-summary:" + str(run),
                "payload": encoded,
                "hash": digest(payload),
                "state_hash": digest([]),
                "decision": decision,
                "summary": "SYNTHETIC notification fixture, no model call",
            }
        )
    with db.begin() as c:
        c.execute(
            text("""INSERT INTO agent_checkpoint.v3_autonomy_workflow_run
            (run_id,trigger_origin,trigger_idempotency_key,trigger_payload,trigger_canonical,trigger_sha256,state_references_sha256)
            VALUES (:id,'SYSTEM',:key,CAST(:payload AS jsonb),:payload,:hash,:state_hash)"""),
            records,
        )
        c.execute(
            text("""INSERT INTO agent_shadow.summary_outbox(run_id,artifact_sha256,decision,summary)
            VALUES (:id,:hash,:decision,:summary)"""),
            records,
        )
    return ["arch-summary:" + str(row["id"]) for row in records]


def test_no_trade_aggregate_trading_date_legacy_account_and_no_backlog_starvation(channel):
    db, runtime, intent, current, sim, bridge = channel
    # Non-UUID ARCH002 account identifiers remain a valid read-only scope.
    binding = replace(bridge.binding, account_id="legacy-shadow-account-" + str(uuid4()))
    day = str(datetime.now(UTC).date())
    next_day = str(datetime.now(UTC).date() + timedelta(days=3))
    refs = _summaries(db, binding, [("NO_TRADE", day)] * 1001 + [("DEFER", next_day)])
    with db.begin() as c:
        assert sync(c, bridge.store, binding) == 1  # 1001 routine abstentions cannot hide later important work.
        assert sync(c, bridge.store, binding) == 0
        daily = report(c, binding, trading_date=day)
        assert daily["no_trade_count"] == 1001 and daily["details_may_be_truncated"]
        later = report(c, binding, trading_date=next_day)
        assert len(later["sources"]) == 1 and later["sources"][0]["source_ref"] == refs[-1]
        assert resolve(c, binding, refs[-1])["status"] == "FOUND"
        assert resolve(c, replace(binding, decision_scope="other-scope"), refs[-1])["status"] == "NOT_FOUND"


def test_bounded_unsent_projection_advances_and_exact_why_ignores_first_page(channel):
    db, runtime, intent, current, sim, bridge = channel
    refs = _summaries(db, bridge.binding, [("DEFER", str(datetime.now(UTC).date()))] * 1001)
    with db.begin() as c:
        assert sync(c, bridge.store, bridge.binding) == 1000
        assert sync(c, bridge.store, bridge.binding) == 1
        assert sync(c, bridge.store, bridge.binding) == 0
        assert resolve(c, bridge.binding, refs[-1])["status"] == "FOUND"


def test_compact_active_claim_resume_preserves_ack_identity_and_never_extends_lease(channel):
    db, runtime, intent, current, sim, bridge = channel
    _trade(channel)
    _sync(channel)
    first = bridge.pull(worker_id="long-bot-response", limit=1, lease_seconds=300)[0]
    assert "source_ref" in first["notification"]["source"]
    assert len(json.dumps(first)) < 6000
    resumed = bridge.pull(worker_id="long-bot-response", limit=1, resume=True)[0]
    assert resumed == first
    assert bridge.pull(worker_id="other-bot-session", limit=1, resume=True) == []
    assert _ack(bridge, resumed)
    assert bridge.pull(worker_id="long-bot-response", resume=True) == []


def test_failed_inbound_request_is_scoped_and_deliverable_without_stopping_business(channel):
    db, runtime, intent, current, sim, bridge = channel
    bridge.ingest(event_id="invalid-why", kind="WHY", payload={"text": "missing source"}, occurred_at=datetime.now(UTC))
    assert GrokInboundWorker(bridge).run_once() == 1
    item = bridge.pull(worker_id="error-reader", limit=1)[0]
    assert item["notification"]["result"]["status"] == "REJECTED"
    assert "系统已安全停止" not in item["notification"]["text"]
    with db.connect() as c:
        assert not c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()
    assert _ack(bridge, item)


def test_notification_projection_failure_cannot_rollback_later_hard_protection(channel, monkeypatch):
    db, runtime, intent, current, sim, bridge = channel
    opening = _trade(channel, close=False)

    def fail(*args, **kwargs):
        raise RuntimeError("injected independent notification writer failure")

    monkeypatch.setattr(bridge.store, "enqueue_notification", fail)
    with pytest.raises(RuntimeError, match="notification writer"):
        _sync(channel)
    crossing = _market(at(17), at(18), bid="5988", ask="5990", same_rule_as=opening)
    assert len(runtime.market_event(crossing, now=crossing.as_of)) == 1
    with db.begin() as c:
        state = sim.state(c)
        assert state.positions == () and state.conservation_residual == 0
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2
