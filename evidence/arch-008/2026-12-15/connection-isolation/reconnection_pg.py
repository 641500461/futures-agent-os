"""Synthetic roles on a private temporary PostgreSQL cluster only. No external requests."""

from datetime import UTC, datetime, timedelta
from dataclasses import replace
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from openai_codex.errors import TransportClosedError
from futures_agent_os.adapters.codex_app_server import LocalProviderDeadlineExceeded
from test_arch_003_shadow_postgresql import setup, WorkflowRunStatus, TriggerOrigin, Transport


@pytest.fixture
def isolated():
    url = os.environ["FAO_DATABASE_URL"]
    assert "fao_arch003_shadow_connectivity" in url
    db = create_engine(url, hide_parameters=True)
    with db.connect() as c:
        name, folder, listen_host, port = c.execute(
            text(
                "SELECT current_database(),current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')"
            )
        ).one()
        assert name == "fao_arch003_shadow_connectivity" and listen_host == ""
        assert Path(folder).samefile(os.environ["TEMPORARY_CLUSTER_DIRECTORY"])
        assert port == os.environ["PGPORT"]
    db.dispose()


@pytest.mark.parametrize(
    "role", ["main_select", "strategy", "pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"]
)
@pytest.mark.parametrize("issue", ["LOCAL_TIMEOUT", "TRANSPORT_UNAVAILABLE", "PROVIDER_UNAVAILABLE"])
def test_disconnect_duplicate_and_fresh_next_round(tmp_path, isolated, role, issue):
    engine, _, event, data, _, coordinator, _, store, workflow, run = setup(tmp_path)
    hits = []

    class Cut(Transport):
        def __call__(self, req):
            if f"role={role}." in req["instructions"]:
                hits.append(role)
                if issue == "LOCAL_TIMEOUT":
                    raise LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
                if issue == "TRANSPORT_UNAVAILABLE":
                    raise TransportClosedError("synthetic do-not-persist-text")
                return dict(
                    status="failed",
                    model=req["model"],
                    model_provider="openai",
                    provider_response_observed=True,
                    timed_out=False,
                    reasoning_effort=req["effort"],
                    reroutes=[],
                    server_requests=[],
                    dynamic_calls=[],
                    provider_failure={"code": "other"},
                    final_texts=[],
                    item_types=["userMessage"],
                )
            return super().__call__(req)

    try:
        first = Cut()
        coordinator.transport = first
        closed = workflow.run(run.run_id, "offline-case", lease_seconds=180)
        assert closed.status is WorkflowRunStatus.DEFERRED
        store.finalize(closed)
        result = store.shadow_decision(closed)["result"]
        assert result["evaluation_status"] == "NOT_EVALUATED" and result["candidate_ready"] is False
        assert result["availability_roles"] == [role] and result["decision"] == "DEFER" and hits == [role]
        assert result["traces"][role]["availability_issue"] == issue
        assert "main_synthesize" not in first.calls
        assert not result["side_effects"] and result["execution_authority"] is False
        if role not in ("main_select", "strategy"):
            assert result["traces"]["strategy"]["output"]["decision"] == "CANDIDATE"
        # Reopening the old workflow must not trigger recovered model calls,
        # backfill a decision, or issue a second outcome.
        next_turn = Transport()
        coordinator.transport = next_turn
        repeated = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
        assert repeated.run_id == run.run_id
        again = workflow.run(run.run_id, "already-closed")
        store.finalize(again)
        assert not next_turn.calls and hits == [role]
        assert store.shadow_decision(again)["result"] == result
        # New market event and snapshot, same account, session and workflow owner.
        next_event = replace(event, scheduled_for=event.scheduled_for + timedelta(seconds=30))
        data["quote_records"][0]["as_of"] = datetime.now(UTC).isoformat()
        new = workflow.trigger(TriggerOrigin.SCHEDULE, next_event.key, next_event.payload())
        assert new.run_id != run.run_id
        finished = workflow.run(new.run_id, "fresh-case", lease_seconds=180)
        store.finalize(finished)
        fresh = store.shadow_decision(finished)["result"]
        assert fresh["candidate_ready"] is True and "evaluation_status" not in fresh
        assert result["snapshot_sha256"] != fresh["snapshot_sha256"]
        assert not fresh["side_effects"] and not fresh["execution_authority"]
        assert next_turn.calls.count("main_synthesize") == 1
        assert all(
            t["input"]["parent_run_id"] == str(new.run_id) and not t["checkpoint_reused"]
            for t in fresh["traces"].values()
        )
        with engine.connect() as c:
            for rid in [run.run_id, new.run_id]:
                assert (
                    c.scalar(text("select count(*) from agent_shadow.summary_outbox where run_id=:id"), dict(id=rid))
                    == 1
                )
                assert (
                    c.scalar(
                        text("select count(*) from agent_shadow.expert_trace where run_id=:id and task_key=:role"),
                        dict(id=rid, role=role),
                    )
                    == 1
                )
            assert not c.scalar(
                text(
                    "SELECT EXISTS(SELECT 1 FROM agent_shadow.expert_trace WHERE run_id=:id AND content::text LIKE '%do-not-persist-text%')"
                ),
                dict(id=run.run_id),
            )
            for table in (
                "arch_trade_intent",
                "grok_simulation_order",
                "grok_simulation_fill",
                "arch_learning_episode",
                "arch_learning_result",
            ):
                assert c.scalar(text("select count(*) from fao." + table)) == 0
    finally:
        engine.dispose()
