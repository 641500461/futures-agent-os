"""Feishu reply fencing and provider receipts in disposable PostgreSQL."""

from datetime import UTC, datetime
import os
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from futures_agent_os.channel_gateway.contracts import InboundEvent, OutboundNotification
from futures_agent_os.channel_gateway.durable import IdentityMapping, OutboxWorker, PostgresGatewayStore
from futures_agent_os.channel_gateway.feishu_main_conversation import FeishuMainConversation

URL = os.environ.get("FAO_FEISHU_DM_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    not URL or not (make_url(URL).database or "").startswith("fao_feishu_dm_test_"),
    reason="requires a dedicated migrated transport test database",
)


def test_private_reply_is_deduplicated_and_provider_receipt_stays_in_scope():
    engine = create_engine(URL)
    store = PostgresGatewayStore(engine, require_identity_mapping=True)
    store.register_mapping(IdentityMapping("feishu", "ou_owner", "oc_dm", "user:operator", "main:research"))
    channel = FeishuMainConversation(store, Mock(), Mock(), actor_id="ou_owner", conversation_id="oc_dm", aliases={})
    event = InboundEvent(
        "feishu",
        "message-1",
        "ou_owner",
        "oc_dm",
        "message",
        {"chat_type": "p2p", "message_type": "text", "content": '{"text":"帮助"}'},
        datetime.now(UTC),
    )
    channel.ingest(event)
    channel.ingest(event)
    assert channel.run_once() == 1
    assert channel.run_once() == 0
    store.enqueue_notification(OutboundNotification("grok", "oc_dm", "CRITICAL", "untouched", "other-channel"))
    store.enqueue_notification(
        OutboundNotification("feishu", "oc_group", "CRITICAL", "untouched", "other-conversation")
    )
    adapter = Mock()
    adapter.send.return_value = "om_realistic_receipt"
    delivery = OutboxWorker(store, {"feishu": adapter}, "send", conversation_id="oc_dm", capture_provider_receipt=True)
    assert delivery.run_once() == ("DELIVERED",)
    assert channel._context("om_realistic_receipt").startswith("可以问")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.inbox")).scalar_one() == 1
        assert connection.execute(text("SELECT task_state FROM fao.agent_task")).scalar_one() == "COMPLETED"
        assert (
            connection.execute(text("SELECT count(*) FROM fao.outbox WHERE delivery_state='PENDING'")).scalar_one() == 2
        )


def test_expired_listener_cannot_publish_late_reply():
    engine = create_engine(URL)
    store = PostgresGatewayStore(engine)
    result = store.ingest(InboundEvent("feishu", "message-2", "ou_owner", "oc_dm", "message", {}, datetime.now(UTC)))
    (old,) = store.claim_tasks("expired", limit=1, lease_seconds=120)
    with engine.begin() as connection:
        connection.execute(
            text("""UPDATE fao.task_lease SET acquired_at=clock_timestamp()-interval '3s',
            heartbeat_at=clock_timestamp()-interval '2s', lease_expires_at=clock_timestamp()-interval '1s'
            WHERE task_id=:task"""),
            {"task": result.task_id},
        )
    reply = OutboundNotification("feishu", "oc_dm", "INFO", "expired", "feishu-main:expired")
    assert not store.complete_task(old.task_id, old.worker_id, old.fencing_token, notification=reply)
    store.recover_expired()
    (current,) = store.claim_tasks("current", limit=1, lease_seconds=120)
    assert current.fencing_token > old.fencing_token
    assert store.complete_task(current.task_id, current.worker_id, current.fencing_token, notification=reply)
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.outbox WHERE idempotency_key='feishu-main:expired'")
            ).scalar_one()
            == 1
        )
