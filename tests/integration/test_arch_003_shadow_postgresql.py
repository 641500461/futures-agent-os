"""Dedicated disposable PostgreSQL tests, never production or historical evidence DBs."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
import runpy

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator, PostgresExpertJournal
from futures_agent_os.agent_orchestration.arch_shadow import ShadowOwner, ShadowStore, build_shadow_workflow
from futures_agent_os.agent_orchestration.v3_durable import (
    PostgresAutonomyWorkflowRepository,
    StageCommand,
    TriggerOrigin,
    WorkflowRunStatus,
    WorkflowStage,
)
from test_arch_002_shadow_postgresql import _event

# Share labelled fixture builders without importing a contract test as a package.
helpers = runpy.run_path(str(Path(__file__).parents[1] / "contract" / "test_arch_003_experts.py"))
Transport, make_registry, make_snapshot = (helpers[name] for name in ("Transport", "registry", "snapshot"))
DATABASE_URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not any(marker in DATABASE_URL for marker in ("arch003_shadow", "arch003_review")),
    reason="requires dedicated arch003 disposable database",
)


def setup(tmp_path):
    engine = create_engine(DATABASE_URL)
    now = datetime.now(UTC)
    event = _event(now)
    # Isolated source contract includes actual values, never metadata-only evidence.
    data = make_snapshot(now)
    data.update(account_id=event.account_id, decision_scope=event.decision_scope)
    for field in ("portfolio_facts", "risk_facts"):
        data[field].update(account_id=event.account_id, decision_scope=event.decision_scope)
    registry = make_registry(tmp_path, now)
    import json

    root = json.loads(registry.path.read_text())
    root["activation"].update(account_id=event.account_id, decision_scope=event.decision_scope)
    registry.path.write_text(json.dumps(root))
    transport = Transport()
    coordinator = ExpertShadowCoordinator(
        registry,
        transport,
        engine,
        {"mode": "DETERMINISTIC", "registered": True, "policy_ref": "governance:fixture", "version": 1},
    )
    repo, store = PostgresAutonomyWorkflowRepository(engine), ShadowStore(engine)

    class Source:
        def read(self, event, now):
            return {
                key: value for key, value in data.items() if key not in {"snapshot_at", "account_id", "decision_scope"}
            }

    owner = ShadowOwner(repo, store, Source(), transport, expert_coordinator=coordinator)
    workflow = build_shadow_workflow(repo, owner)
    run = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    return engine, now, event, data, transport, coordinator, repo, store, workflow, run


def test_existing_workflow_entry_persists_main_experts_outbox_and_zero_orders(tmp_path):
    engine, now, event, data, transport, coordinator, repo, store, workflow, run = setup(tmp_path)
    result = workflow.run(run.run_id, "arch003-test", lease_seconds=180)
    assert result.status is WorkflowRunStatus.DEFERRED
    store.finalize(result)
    exported = store.shadow_decision(result)
    assert exported["result"]["candidate_ready"] is True
    assert exported["result"]["side_effects"] == []
    assert len(transport.calls) == 8
    assert workflow.run(run.run_id, "another").status is WorkflowRunStatus.DEFERRED
    store.finalize(repo.load(run.run_id))
    assert len(transport.calls) == 8
    with engine.connect() as con:
        assert (
            con.execute(
                text("SELECT count(*) FROM agent_shadow.expert_trace WHERE run_id=:run"), {"run": run.run_id}
            ).scalar_one()
            == 8
        )
        assert (
            con.execute(
                text("SELECT count(*) FROM agent_shadow.summary_outbox WHERE run_id=:run"), {"run": run.run_id}
            ).scalar_one()
            == 1
        )
        assert con.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert con.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
    engine.dispose()


def test_role_checkpoints_recover_across_fence_without_provider_repeat(tmp_path, monkeypatch):
    engine, now, event, data, transport, coordinator, repo, store, workflow, run = setup(tmp_path)
    claimed = repo.claim(run.run_id, "first", lease_seconds=180, now=now)
    command = StageCommand(
        run.run_id, WorkflowStage.OPPORTUNITY_SCAN, "expert", TriggerOrigin.SCHEDULE, (), claimed.fencing_token, "first"
    )

    class SimulatedCrash(BaseException):
        pass

    original = PostgresExpertJournal.put

    def crash_after_synthesis(self, key, request_hash, trace):
        result = original(self, key, request_hash, trace)
        if key == "main_synthesize":
            raise SimulatedCrash()
        return result

    monkeypatch.setattr(PostgresExpertJournal, "put", crash_after_synthesis)
    with pytest.raises(SimulatedCrash):
        coordinator(command, data, now)
    assert len(transport.calls) == 8
    monkeypatch.setattr(PostgresExpertJournal, "put", original)
    with engine.begin() as con:
        con.execute(
            text(
                "UPDATE agent_checkpoint.v3_autonomy_workflow_run SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE run_id=:run"
            ),
            {"run": run.run_id},
        )
    recovered = repo.claim(run.run_id, "second", lease_seconds=180, now=datetime.now(UTC))
    command2 = StageCommand(
        run.run_id,
        WorkflowStage.OPPORTUNITY_SCAN,
        "expert",
        TriggerOrigin.SCHEDULE,
        (),
        recovered.fencing_token,
        "second",
    )
    result = coordinator(command2, data, datetime.now(UTC))
    assert result["candidate_ready"] is True, result
    assert len(transport.calls) == 8
    assert all(trace["checkpoint_reused"] for trace in result["traces"].values())
    with pytest.raises(RuntimeError, match="stale"):
        PostgresExpertJournal(engine, command, datetime.now(UTC) + timedelta(seconds=30)).put(
            "stale", "abc", {"status": "FAILED"}
        )
    engine.dispose()
