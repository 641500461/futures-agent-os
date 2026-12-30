"""Installed channel context labels change only after exact configuration proof."""

import pytest
from sqlalchemy import text
from futures_agent_os.channel_gateway.grok_pull import GrokBinding, GrokPullBridge
from futures_agent_os.channel_gateway.grok_sources import sync, report, resolve
from futures_agent_os.channel_gateway.grok_inbound import GrokInboundWorker
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move  # noqa:F401


@pytest.fixture
def setup(request):
    return request.getfixturevalue("producer_setup")


def test_installed_context_scope_dedup_and_old_sent_payload_preserved(setup):
    from datetime import datetime, UTC
    from uuid import UUID

    db, _, intent, _, _ = setup
    move(db, intent)
    original = GrokBinding(str(intent.plan.account_id.value), "test", ("strategy:test",), "futures-agent-os")
    isolated = GrokPullBridge(db, original)
    assert isolated.binding.evidence_scope == "ISOLATED_SYNTHETIC_AND_HISTORICAL_RESEARCH"
    isolated.register()
    with db.begin() as c:
        sync(c, isolated.store, isolated.binding)
    saw_old = False
    while items := isolated.pull(worker_id="scope-old", limit=100):
        saw_old = True
        for item in items:
            assert isolated.acknowledge(
                outbox_id=UUID(item["outbox_id"]),
                attempt_number=item["attempt_number"],
                worker_id="scope-old",
                content_sha256=item["content_sha256"],
                receipt_ref="grok-bot-read:" + str(item["outbox_id"]),
            )
    assert saw_old
    with db.connect() as c:
        before = [
            dict(row)
            for row in c.execute(
                text(
                    "SELECT outbox_id,payload,payload_sha256,delivery_state FROM fao.outbox WHERE payload->'payload'->>'binding_key'=:key ORDER BY outbox_id"
                ),
                {"key": original.key},
            ).mappings()
        ]
    installed = GrokPullBridge(db, original, installed_config_version="v1")
    assert installed.binding.key == original.key
    assert original.evidence_scope == "ISOLATED_SYNTHETIC_AND_HISTORICAL_RESEARCH"
    assert installed.binding.evidence_scope == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION"
    with db.begin() as c:
        assert sync(c, installed.store, installed.binding) == 0
        after = [
            dict(row)
            for row in c.execute(
                text(
                    "SELECT outbox_id,payload,payload_sha256,delivery_state FROM fao.outbox WHERE payload->'payload'->>'binding_key'=:key ORDER BY outbox_id"
                ),
                {"key": original.key},
            ).mappings()
        ]
        assert before == after
        source = resolve(c, installed.binding, "producer-transition:" + str(intent.plan.account_id.value) + ":test:1")
        assert source["evidence_scope"] == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION"
        assert (
            report(c, installed.binding, trading_date="2026-10-30")["evidence_scope"]
            == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION"
        )
    installed.ingest(
        event_id="scope:status:" + str(intent.plan.account_id.value),
        kind="STATUS",
        payload={},
        occurred_at=datetime.now(UTC),
    )
    assert GrokInboundWorker(installed).run_once() == 1
    reply = installed.pull(worker_id="scope-new", limit=1)
    assert reply and reply[0]["notification"]["evidence_scope"] == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION"
    installed.ingest(
        event_id="scope:invalid:" + str(intent.plan.account_id.value),
        kind="WHY",
        payload={},
        occurred_at=datetime.now(UTC),
    )
    assert GrokInboundWorker(installed).run_once() == 1
    invalid = installed.pull(worker_id="scope-error", limit=1)
    assert invalid[0]["notification"]["evidence_scope"] == "INSTALLED_LOCAL_RESEARCH_AND_SIMULATION"
    assert invalid[0]["notification"]["result"]["status"] == "REJECTED"


def test_wrong_installed_configuration_rejected_before_normalization(setup):
    db, _, intent, _, _ = setup
    move(db, intent)
    binding = GrokBinding(str(intent.plan.account_id.value), "test", ("strategy:test",), "futures-agent-os")
    with pytest.raises(ValueError, match="EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED"):
        GrokPullBridge(db, binding, installed_config_version="wrong")
    assert binding.evidence_scope == "ISOLATED_SYNTHETIC_AND_HISTORICAL_RESEARCH"
