"""Independent ARCH006 probes: real isolated SQL and canonical owner facts."""

import sys
from pathlib import Path
from dataclasses import replace
from datetime import UTC, datetime
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID
from decimal import Decimal

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_arch_006_grok_channel_postgresql import channel as _channel, _trade, _sync, _ack  # noqa: E402
from test_arch_004_plan_owner_postgresql import setup as canonical_setup, simulation_db  # noqa: E402,F401
from futures_agent_os.channel_gateway.grok_inbound import GrokInboundWorker  # noqa: E402
from futures_agent_os.channel_gateway.grok_pull import GrokPullBridge  # noqa: E402
from futures_agent_os.channel_gateway.grok_sources import sources, resolve, report  # noqa: E402
from futures_agent_os.agent_orchestration.v3_durable import PostgresAutonomyWorkflowRepository, TriggerOrigin  # noqa: E402
from futures_agent_os.decision.risk_reduction import RiskReductionRequest, ProtectionTriggerKind  # noqa: E402
from futures_agent_os.shared_kernel import EntityId  # noqa: E402


@pytest.fixture(name="channel")
def channel_fixture(request):
    yield from _channel.__wrapped__(request)


def test_concurrent_exact_ack_creates_single_receipt(channel):
    engine, _, _, _, _, bridge = channel
    _trade(channel)
    _sync(channel)
    item = bridge.pull(worker_id="review-ack", limit=1)[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(lambda _: _ack(bridge, item), range(4)))
    with engine.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.grok_channel_receipt WHERE outbox_id=:id"),
                {"id": UUID(item["outbox_id"])},
            ).scalar_one()
            == 1
        )


def test_conversation_or_actor_binding_cannot_claim_or_ack_another_scope(channel):
    _, _, _, _, _, bridge = channel
    _trade(channel)
    _sync(channel)
    item = bridge.pull(worker_id="review-scope", limit=1)[0]
    for change in ({"conversation_id": "different-conversation"}, {"actor_id": "another-actor"}):
        foreign = GrokPullBridge(bridge.engine, replace(bridge.binding, **change))
        assert foreign.pull(worker_id="foreign") == []
        assert not _ack(foreign, item)
    assert all(not r["provider_ack"] and not r["user_read"] for r in bridge.status())


def test_protocol_error_has_scoped_durable_reply_and_does_not_claim_service_stopped(channel):
    engine, _, _, _, _, bridge = channel
    bridge.ingest(
        event_id="review-bad-report",
        kind="REPORT",
        payload={"trading_date": "not-a-date"},
        occurred_at=datetime.now(UTC),
    )
    assert GrokInboundWorker(bridge).run_once() == 1
    replies = bridge.pull(worker_id="review-error")
    assert len(replies) == 1
    body = replies[0]["notification"]
    assert body["bot_id"] == bridge.binding.bot_id
    assert body["result"]["status"] == "REJECTED"
    with engine.connect() as c:
        original = c.execute(
            text("SELECT payload FROM fao.outbox WHERE outbox_id=:id"), {"id": UUID(replies[0]["outbox_id"])}
        ).scalar_one()
        assert original["payload"]["binding_key"] == bridge.binding.key
    assert "系统已安全停止" not in body["text"]


def test_unfilled_protection_tightening_is_risk_notification_before_exit(channel):
    engine, runtime, _, _, _, bridge = channel
    market = _trade(channel, close=False)
    with engine.connect() as c:
        lot = c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one()
    request = RiskReductionRequest(
        EntityId.new("reduction_request"),
        EntityId("position_lot", lot["lot_id"]),
        lot["position_version"],
        lot["quantity"],
        Decimal("5995"),
        ProtectionTriggerKind.TRAILING_STOP,
        "review-tighten-no-close",
        market.as_of,
    )
    assert runtime.submit_reduction(request, market=market, now=market.as_of)["outcome"] == "VALIDATED"
    with engine.connect() as c:
        risk = [r for r in sources(c, bridge.binding) if r["kind"] == "RISK_REDUCTION"]
        assert len(risk) == 1 and risk[0]["source_ref"] == "arch-risk:review-tighten-no-close"
        assert risk[0]["facts"]["request"]["expected_position_version"] == lot["position_version"]
    _sync(channel)
    assert bridge.pull(worker_id="review-risk", limit=1)[0]["severity"] == "RISK"


def test_handler_effect_and_reply_rollback_atomically_before_restart(channel, monkeypatch):
    engine, _, _, _, _, bridge = channel
    bridge.ingest(
        event_id="review-pause-crash", kind="PAUSE", payload={"user_authorized": True}, occurred_at=datetime.now(UTC)
    )
    original = bridge.store.enqueue_notification

    def crash(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("review crash after reply SQL")

    monkeypatch.setattr(bridge.store, "enqueue_notification", crash)
    worker = GrokInboundWorker(bridge)
    with pytest.raises(RuntimeError, match="review crash"):
        worker.run_once()
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.outbox")).scalar_one() == 0
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.grok_operator_command WHERE request_id LIKE :prefix"),
                {"prefix": "arch006:" + bridge.binding.key[:20] + ":%"},
            ).scalar_one()
            == 0
        )
    monkeypatch.setattr(bridge.store, "enqueue_notification", original)
    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE fao.task_lease SET acquired_at=clock_timestamp()-interval '3 seconds',heartbeat_at=clock_timestamp()-interval '2 seconds',lease_expires_at=clock_timestamp()-interval '1 second'"
            )
        )
    assert GrokInboundWorker(bridge).run_once() == 1
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.outbox")).scalar_one() == 1
        assert (
            c.execute(
                text("SELECT task_state FROM fao.agent_task WHERE envelope->>'event_id'='review-pause-crash'")
            ).scalar_one()
            == "COMPLETED"
        )


def test_compact_resume_preserves_exact_attempt_and_does_not_extend_lease(channel):
    _, _, _, _, _, bridge = channel
    _trade(channel)
    _sync(channel)
    original = bridge.pull(worker_id="review-resume", limit=1)[0]
    resumed = bridge.pull(worker_id="review-resume", limit=1, resume=True)[0]
    for field in ("outbox_id", "attempt_number", "content_sha256", "lease_expires_at", "notification"):
        assert resumed[field] == original[field]
    assert bridge.pull(worker_id="other-worker", limit=1, resume=True) == []
    assert _ack(bridge, resumed)


def test_many_old_no_trade_summaries_do_not_starve_new_scope_day_or_exact_reference(channel):
    engine, _, _, _, _, bridge = channel
    repository = PostgresAutonomyWorkflowRepository(engine)
    with engine.begin() as c:
        for i in range(1002):
            day = "2026-10-29" if i < 1001 else "2026-10-30"
            run = repository.create_in_connection(
                c,
                TriggerOrigin.SCHEDULE,
                f"review-pagination:{bridge.binding.key}:{i}",
                {
                    "account_id": bridge.binding.account_id,
                    "decision_scope": bridge.binding.decision_scope,
                    "trading_date": day,
                    "test_scope": "SYNTHETIC_NOTIFICATION_SOURCE_NO_MODEL",
                },
            )
            c.execute(
                text(
                    "INSERT INTO agent_shadow.summary_outbox(run_id,artifact_sha256,decision,summary) VALUES (:id,:sha,:decision,:summary)"
                ),
                {
                    "id": run.run_id,
                    "sha": "a" * 64,
                    "decision": "NO_TRADE" if i < 1001 else "DEFER",
                    "summary": "explicit synthetic notification projection test",
                },
            )
        newest_ref = "arch-summary:" + str(run.run_id)
    assert _sync(channel) == 1
    with engine.connect() as c:
        assert resolve(c, bridge.binding, newest_ref)["status"] == "FOUND"
        current = report(c, bridge.binding, trading_date="2026-10-30")
        assert newest_ref in current["source_refs"] and current["no_trade_count"] == 0
        old = report(c, bridge.binding, trading_date="2026-10-29")
        assert old["no_trade_count"] == 1001 and old["details_may_be_truncated"]
