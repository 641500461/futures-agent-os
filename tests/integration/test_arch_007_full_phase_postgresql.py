"""Disposable PostgreSQL complete phase; all provider outputs are fixtures."""

import json
import os
import runpy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseCoordinator
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.full_plan_reviews import verify_stored_plan_reviews
from futures_agent_os.agent_orchestration.v3_durable import PostgresAutonomyWorkflowRepository, TriggerOrigin
from futures_agent_os.decision import TradePlan, TradeAction, TradeDirection, ProtectionIntent
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.shared_kernel import EntityId, RecordedAt

helpers = runpy.run_path(str(Path(__file__).parents[1] / "contract" / "test_arch_007_full_phase.py"))
URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("arch007" not in URL, reason="requires dedicated arch007 disposable database")


def setup(tmp_path, mutation=None):
    engine = create_engine(URL)
    now = datetime.now(UTC)
    account = EntityId.new("simulation_account")
    snapshot = {
        "purpose": "RESEARCH",
        "account_id": str(account),
        "decision_scope": "ag-shadow",
        "instrument": "SHFE.ag2612",
        "snapshot_at": now.isoformat(),
    }
    common = {
        "owner": "deterministic_domain",
        "source_ref": "fixture:owner",
        "schema_version": "owner-research-snapshot-v1",
        "account_id": str(account),
        "decision_scope": "ag-shadow",
        "as_of": now.isoformat(),
        "available_at": now.isoformat(),
    }
    snapshot["portfolio_facts"] = {**common, "cash": "1000000", "equity": "1000000", "positions": [], "exposures": {}}
    snapshot["risk_facts"] = {
        **common,
        "reserved_risk": "0",
        "available_risk": "1000",
        "risk_status": "APPROVE",
        "limits": {"single_loss": "500"},
    }
    kinds = (
        "market_state_assessment",
        "evidence_synthesis",
        "strategy_candidate",
        "pre_trade_critique",
        "portfolio_proposal",
        "risk_assessment",
    )
    candidate = {
        "candidate_ready": True,
        "snapshot_sha256": digest(snapshot),
        "research_binding": {
            "hypothesis_ref": "h",
            "strategy_ref": "strategy:ag",
            "strategy_version": "v1",
            "scope": {"instrument": "SHFE.ag2612", "decision_scope": "ag-shadow"},
            "horizon": "intraday",
        },
        "traces": {
            r: {"status": "COMPLETED"}
            for r in ("market_regime", "research", "strategy", "pre_trade_critic", "portfolio", "risk_analyst")
        },
        "artifact_registry": {f"fixture:{k}": {"ref": {"artifact_kind": k}} for k in kinds},
    }
    created = RecordedAt.from_datetime(now - timedelta(seconds=1))
    expires = RecordedAt.from_datetime(now + timedelta(minutes=5))
    plan = TradePlan(
        EntityId.new("trade_plan"),
        account,
        "SHFE.ag2612",
        "strategy:ag",
        TradeAction.OPEN,
        TradeDirection.LONG,
        Decimal(1),
        Decimal(100),
        ProtectionIntent(
            Decimal(95), Decimal(50), created_at=created, take_profit_price=Decimal(110), time_limit_at=expires
        ),
        "support persists",
        "support breaks",
        (digest(snapshot),),
        "sha256:" + digest(snapshot),
        expires,
        created_at=created,
    )
    intent = FullTradeIntent(
        plan,
        Decimal(99),
        Decimal(101),
        Decimal(50),
        "",
        "pending:c",
        "pending:p",
        "pending:r",
        ThesisInvalidationSpec("bid", "LT", Decimal(95), 1),
    ).payload()
    economic = {
        k: v
        for k, v in intent.items()
        if k not in {"critic_ref", "portfolio_ref", "risk_analysis_ref", "critic_plan_hash"}
    }
    transport = helpers["Transport"](json.loads(json.dumps(economic)), mutation)
    path = helpers["registry"](tmp_path, now, str(account))
    coord = FullPhaseCoordinator(engine, path, transport)
    repo = PostgresAutonomyWorkflowRepository(engine)
    run = (
        repo.create_run(
            trigger_origin=TriggerOrigin.SYSTEM,
            trigger_idempotency_key="arch007-full-test:" + str(account),
            trigger_payload={"fixture": True},
        )
        if hasattr(repo, "create_run")
        else None
    )
    if run is None:
        from futures_agent_os.agent_orchestration.arch_shadow import ShadowOwner, ShadowStore, build_shadow_workflow

        workflow = build_shadow_workflow(repo, ShadowOwner(repo, ShadowStore(engine), None, transport))
        run = workflow.trigger(TriggerOrigin.SYSTEM, "arch007-full-test:" + str(account), {"fixture": True})
    repo.claim(run.run_id, "full-phase-test", lease_seconds=180, now=now)
    return (
        engine,
        coord,
        transport,
        dict(
            run_id=run.run_id,
            snapshot=snapshot,
            candidate=candidate,
            account_id=account,
            strategy_ref="strategy:ag",
            decision_scope="ag-shadow",
            now=now,
        ),
    )


@pytest.mark.parametrize("model", ["gpt-6.1-sol", "gpt-6.2-sol"])
def test_complete_plan_three_reviews_exact_subject_and_checkpoint_replay(tmp_path, model):
    engine, coord, transport, args = setup(tmp_path)
    if model != "gpt-6.1-sol":
        root = json.loads(coord.registry.path.read_text())
        for role, entry in root["profiles"].items():
            profile = helpers["FullPhaseProfile"](**{**entry["config"], "model": model})
            qualification = helpers["invoke"](
                profile,
                entry["qualification"]["input"],
                lambda request: {**helpers["Transport"]()(request), "model": model},
            )
            assert qualification["status"] == "COMPLETED"
            entry.update(config=qualification["profile"]["config"], qualification=qualification)
        root["activation"]["profiles_sha256"] = digest(
            {role: entry["qualification"]["profile_sha256"] for role, entry in root["profiles"].items()}
        )
        coord.registry.path.write_text(json.dumps(root))
    original_transport = coord.transport
    seen_inputs = []

    def provider(request):
        context = json.loads(request["input"])
        seen_inputs.append(context)
        assert context["candidate_sha256"] == digest(args["candidate"])
        assert "traces" not in context["candidate"] and "bindings" not in context["candidate"]
        assert set(context["candidate"]["artifact_registry"]) == set(args["candidate"]["artifact_registry"])
        return {**original_transport(request), "model": model}

    coord.transport = provider
    result = coord.run(**args)
    assert result["decision"] == "FULL_PLAN", result
    assert len(seen_inputs) == 5
    assert len(transport.calls) == 5
    intent = FullTradeIntent.hydrate(result["intent"])
    with engine.connect() as con:
        assert verify_stored_plan_reviews(con, intent, RecordedAt.from_datetime(datetime.now(UTC)))
        for ref in (intent.critic_ref, intent.portfolio_ref, intent.risk_analysis_ref):
            content = con.execute(
                text("SELECT content FROM agent_shadow.full_plan_review WHERE artifact_ref=:ref"), {"ref": ref}
            ).scalar_one()
            assert content["model"] == model
            assert content["effort"] == "low"
        assert con.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert con.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
    replay = coord.run(**args)
    assert replay == result and len(transport.calls) == 5
    engine.dispose()


@pytest.mark.parametrize("mutation", ["subject", "review"])
def test_main_economic_change_or_review_disagreement_defers(tmp_path, mutation):
    engine, coord, transport, args = setup(tmp_path, mutation)
    result = coord.run(**args)
    assert result["decision"] == "DEFER" and result["intent"] is None, result
    assert "main_plan" not in transport.calls if mutation == "review" else "main_plan" in transport.calls
    engine.dispose()


def test_profile_revision_changed_after_review_cannot_be_finalized(tmp_path, monkeypatch):
    engine, coord, transport, args = setup(tmp_path)
    original = coord.registry.resolve
    changed = False
    original_transport = coord.transport

    def provider(request):
        nonlocal changed
        receipt = original_transport(request)
        if "role=main_plan." in request["instructions"]:
            changed = True
        return receipt

    def resolve(role, **scope):
        profile, identity = original(role, **scope)
        if changed and role == "portfolio":
            identity = {**identity, "config": {**identity["config"], "revision": 99}}
        return profile, identity

    coord.transport = provider
    monkeypatch.setattr(coord.registry, "resolve", resolve)
    result = coord.run(**args)
    assert (
        result["decision"] == "DEFER" and result["intent"] is None and result["reason"] == "FULL_PHASE_PROFILE_CHANGED"
    ), result
    engine.dispose()


def test_model_calls_have_no_open_workflow_lock_and_stale_writer_is_rejected(tmp_path):
    engine, coord, transport, args = setup(tmp_path)
    original = coord.transport
    first = True

    def provider(request):
        nonlocal first
        # A second connection can lock the same run during every provider call.
        with engine.begin() as con:
            con.execute(
                text(
                    "SELECT run_id FROM agent_checkpoint.v3_autonomy_workflow_run WHERE run_id=:run FOR UPDATE NOWAIT"
                ),
                {"run": args["run_id"]},
            )
            if first:
                con.execute(
                    text(
                        "UPDATE agent_checkpoint.v3_autonomy_workflow_run SET fencing_token=fencing_token+1 WHERE run_id=:run"
                    ),
                    {"run": args["run_id"]},
                )
                first = False
        return original(request)

    coord.transport = provider
    result = coord.run(**args)
    assert result["decision"] == "DEFER" and result["intent"] is None
    assert "stale" in result["reason"]
    with engine.connect() as con:
        assert (
            con.execute(
                text("SELECT count(*) FROM agent_shadow.expert_trace WHERE run_id=:run"), {"run": args["run_id"]}
            ).scalar_one()
            == 0
        )
    engine.dispose()


@pytest.mark.parametrize(
    "role", ["market_regime", "research", "strategy", "pre_trade_critic", "portfolio", "risk_analyst"]
)
def test_each_missing_required_candidate_product_defers_without_model_calls(tmp_path, role):
    engine, coord, transport, args = setup(tmp_path)
    del args["candidate"]["traces"][role]
    result = coord.run(**args)
    assert result["decision"] == "DEFER" and result["reason"] == "REQUIRED_CANDIDATE_ARTIFACT_MISSING"
    assert not transport.calls
    engine.dispose()
