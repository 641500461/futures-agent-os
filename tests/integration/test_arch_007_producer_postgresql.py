"""Stable producer handoff through actual canonical owner transactions."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from futures_agent_os.shared_kernel import EntityId
from test_arch_004_plan_owner_postgresql import _approve
import pytest
from sqlalchemy import text
from futures_agent_os.decision.producer_fence import (
    transition,
    claim_for_strategy,
    INTERNAL_PRODUCER,
    LEGACY_PRODUCER,
    require_producer,
    lock_account,
)
from test_arch_004_plan_owner_postgresql import setup as owner_setup, simulation_db  # noqa:F401

pytestmark = pytest.mark.skipif(not os.environ.get("FAO_DATABASE_URL"), reason="disposable PostgreSQL required")


@pytest.fixture
def setup(request):
    assert "fao_arch007_shadow_" in os.environ["FAO_DATABASE_URL"]
    value = request.getfixturevalue("owner_setup")
    db = value[0]
    with db.begin() as c:
        for table in (
            "arch_legacy_work_transfer",
            "arch_producer_history",
            "arch_producer_strategy",
            "arch_producer_binding",
        ):
            c.execute(text("DELETE FROM fao." + table))
    yield value
    with db.begin() as c:
        for table in (
            "arch_legacy_work_transfer",
            "arch_producer_history",
            "arch_producer_strategy",
            "arch_producer_binding",
        ):
            c.execute(text("DELETE FROM fao." + table))


def move(db, intent, generation=0, config="v1", state="ACTIVE", producer=INTERNAL_PRODUCER):
    with db.begin() as c:
        return transition(
            c,
            account_id=intent.plan.account_id.value,
            decision_scope="test",
            strategies=("strategy:test", "grok-bot-discretionary-v1"),
            expected_generation=generation,
            producer_id=producer,
            config_version=config,
            state=state,
            evidence_ref="test:handoff",
        )


def claim(db, intent):
    with db.connect() as c:
        return claim_for_strategy(c, intent.plan.account_id.value, "strategy:test")


def test_real_owner_accepts_current_and_rejects_stale_generation(setup):
    db, runtime, intent, current, sim = setup
    move(db, intent)
    old = claim(db, intent)
    move(db, intent, 1, "v2")
    stale_intent = _approve(db, replace(intent, plan=replace(intent.plan, plan_id=EntityId.new("trade_plan"))))
    rejected = runtime.submit("stale", stale_intent, now=current[0].market.as_of, producer_claim=old)
    assert rejected["outcome"] == "REJECT" and "PRODUCER_FENCE_STALE" in rejected["reason"]
    accepted = runtime.submit("current", intent, now=current[0].market.as_of, producer_claim=claim(db, intent))
    assert accepted["outcome"] == "RESOLVED", accepted
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1


def test_concurrent_transition_one_generation_winner(setup):
    db, _, intent, _, _ = setup

    def run(version):
        try:
            return move(db, intent, config=version)["generation"]
        except ValueError as e:
            return str(e)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(run, ("a", "b")))
    assert sorted(map(str, results)) == ["1", "PRODUCER_TRANSITION_CONFLICT"]


def test_aba_rollback_does_not_reactivate_old_tokens_or_legacy(setup):
    db, _, intent, _, _ = setup
    move(db, intent)
    first = claim(db, intent)
    move(db, intent, 1, "v2")
    move(db, intent, 2, "v1", "PAUSED_NEW_OPEN")
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        with pytest.raises(ValueError, match="FENCE_STALE"):
            require_producer(c, intent.plan.account_id.value, "strategy:test", first, route=INTERNAL_PRODUCER)
        with pytest.raises(ValueError, match="NEW_OPEN_PAUSED"):
            require_producer(
                c, intent.plan.account_id.value, "strategy:test", claim(db, intent), route=INTERNAL_PRODUCER
            )
    with pytest.raises(ValueError, match="LEGACY_REACTIVATION"):
        move(db, intent, 3, "old", "ACTIVE", LEGACY_PRODUCER)
    with db.connect() as c:
        assert c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()


def test_installed_scope_rejects_unmapped_legacy_owner(setup):
    db, _, intent, _, _ = setup
    move(db, intent)
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        with pytest.raises(ValueError, match="SCOPE_UNBOUND"):
            require_producer(c, intent.plan.account_id.value, "unknown-old-strategy", None, route=LEGACY_PRODUCER)


def test_rollback_cancels_unfilled_open_preserves_account_and_hard_protection(setup):
    from arch004_market_fixture import _market, at

    db, runtime, intent, current, sim = setup
    move(db, intent)
    result = runtime.submit("open", intent, now=current[0].market.as_of, producer_claim=claim(db, intent))
    assert result["outcome"] == "RESOLVED"
    later = _market(at(15), at(16), same_rule_as=current[0].market)
    assert runtime.market_event(later, now=later.as_of)
    with db.connect() as c:
        before = dict(c.execute(text("SELECT * FROM fao.grok_simulation_account")).mappings().one())
        lots = c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one()
    assert lots == 1
    move(db, intent, 1, "v2", "PAUSED_NEW_OPEN")
    with db.connect() as c:
        assert dict(c.execute(text("SELECT * FROM fao.grok_simulation_account")).mappings().one()) == before
    stop = _market(at(17), at(18), bid="5980", ask="5981", same_rule_as=current[0].market)
    assert runtime.market_event(stop, now=stop.as_of)
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0


def test_research_revoked_reports_preserved_and_channel_readable(setup):
    from datetime import datetime, UTC, timedelta
    from uuid import uuid4
    from futures_agent_os.channel_gateway.grok_pull import GrokBinding
    from futures_agent_os.channel_gateway.grok_sources import sources

    db, _, intent, _, _ = setup
    ids = {kind: uuid4() for kind in ("RESEARCH_CONTEXT", "DAILY_REPORT", "STRATEGY_COMPARISON", "TRADE_REVIEW")}
    now = datetime.now(UTC)
    with db.begin() as c:
        for kind, key in ids.items():
            c.execute(
                text("""INSERT INTO fao.grok_operator_work(work_id,dedupe_key,kind,status,payload,due_at,expires_at,claim_request_id,lease_until,created_at,updated_at)
            VALUES(:id,:key,:kind,'CLAIMED','{"trading_date":"2026-10-30","original":"retained"}',:now,:expires,'old:claim',:expires,:now,:now)"""),
                {"id": key, "key": str(key), "kind": kind, "now": now, "expires": now + timedelta(minutes=10)},
            )
    move(db, intent)
    with db.connect() as c:
        rows = {
            r["kind"]: dict(r)
            for r in c.execute(
                text("SELECT * FROM fao.grok_operator_work WHERE work_id=ANY(:ids)"), {"ids": list(ids.values())}
            ).mappings()
        }
        assert rows["RESEARCH_CONTEXT"]["status"] == "EXPIRED"
        for kind in ids.keys() - {"RESEARCH_CONTEXT"}:
            assert rows[kind]["status"] == "CLAIMED" and rows[kind]["payload"]["original"] == "retained"
        binding = GrokBinding(str(intent.plan.account_id.value), "test", ("strategy:test",), "test-conversation")
        for kind in ids.keys() - {"RESEARCH_CONTEXT"}:
            found = sources(c, binding, only_ref="legacy-work:" + str(ids[kind]))
            assert len(found) == 1 and found[0]["kind"] == "LEGACY_PENDING_REVIEW_REPORT"


def test_reviewed_registration_candidate_stays_paused_health_false(setup, tmp_path):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace
    from datetime import datetime, UTC, timedelta

    module = runpy.run_path(str(Path(__file__).parents[2] / "scripts/manage_arch_producer.py"))
    db, _, intent, _, _ = setup
    with db.begin() as c:
        c.execute(text("UPDATE fao.grok_operator_control SET paused=true WHERE singleton"))
    args = SimpleNamespace(
        instrument="SHFE.ag2612",
        strategy="grok-bot-discretionary-v1",
        session=["DAY", "NIGHT"],
        expires_at=(datetime.now(UTC) + timedelta(days=1)).isoformat(),
        scope="existing-ag",
        run_versions="a" * 64,
        qualified_ref="qualified:test",
        config_version="config:test",
        evidence_ref="evidence:test",
        expected_generation=0,
    )
    with db.connect() as c:
        v = module["prepare"](c, args)
    assert v["health_permits"] is False and v["scope"]["quantity_ceiling"] == "1"
    with db.begin() as c:
        result = module["apply"](c, v)
    assert result["state"] == "PAUSED_NEW_OPEN"
    with db.connect() as c:
        assert (
            c.execute(
                text("SELECT permits FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            ).scalar_one()
            is not False
        )  # existing fixture permit is preserved, never expanded
        assert c.execute(text("SELECT paused FROM fao.grok_operator_control")).scalar_one()


@pytest.mark.parametrize("complete", [False, True])
def test_internal_workflow_actual_source_main_trace_without_old_main_db_binding(setup, tmp_path, complete):
    import json
    import runpy
    from pathlib import Path
    from datetime import datetime, UTC
    from dataclasses import replace
    from futures_agent_os.agent_orchestration.arch_shadow import ShadowStore, SourceQuoteReader, build_shadow_workflow
    from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator
    from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseCoordinator
    from futures_agent_os.agent_orchestration.internal_runtime import InternalOwner
    from futures_agent_os.agent_orchestration.v3_durable import PostgresAutonomyWorkflowRepository, TriggerOrigin
    from test_arch_002_shadow_postgresql import _event

    helpers = runpy.run_path(str(Path(__file__).parents[1] / "contract/test_arch_003_experts.py"))
    fullhelpers = runpy.run_path(str(Path(__file__).parents[1] / "contract/test_arch_007_full_phase.py"))
    db, planowner, intent, current, _ = setup
    move(db, intent)
    now = datetime.now(UTC)
    registry = helpers["registry"](tmp_path, now)
    root = json.loads(registry.path.read_text())
    root["activation"].update(account_id=str(intent.plan.account_id), decision_scope="test")
    registry.path.write_text(json.dumps(root))
    binding003 = {
        "hypothesis_ref": "fixture:hypothesis",
        "strategy_ref": "strategy:test",
        "strategy_version": "1",
        "scope": {"instrument": intent.plan.instrument, "decision_scope": "test"},
        "horizon": "intraday",
    }
    transport003 = helpers["Transport"](
        candidate=complete, change={"main_select": {"research_binding": binding003}} if complete else {}
    )
    economic = {
        k: v
        for k, v in intent.payload().items()
        if k not in {"critic_ref", "portfolio_ref", "risk_analysis_ref", "critic_plan_hash"}
    }
    transportfull = fullhelpers["Transport"](economic)

    def transport(request):
        if request["instructions"].startswith("arch007-full-phase"):
            context = json.loads(request["input"])
            transportfull.intent["plan"]["evidence_refs"] = [context["allowed_refs"][0]]
            transportfull.intent["plan"]["snapshot_ref"] = "sha256:" + context["allowed_refs"][0]
            return transportfull(request)
        return transport003(request)

    coordinator = ExpertShadowCoordinator(
        registry,
        transport,
        db,
        {"mode": "DETERMINISTIC", "registered": True, "policy_ref": "fixture:registered", "version": 1},
    )
    repo = PostgresAutonomyWorkflowRepository(db)
    store = ShadowStore(db)
    fullpath = fullhelpers["registry"](tmp_path, now, str(intent.plan.account_id))
    fullroot = json.loads(fullpath.read_text())
    fullroot["activation"].update(decision_scope="test", strategy_ref="strategy:test")
    fullpath.write_text(json.dumps(fullroot))
    full = FullPhaseCoordinator(db, fullpath, transport)

    class LabelledSyntheticResearch(SourceQuoteReader):
        def read(self, event, at):
            values = super().read(event, at)
            synthetic = helpers["snapshot"](at)
            values["research_fields"] = synthetic["research_fields"]
            values["research_evidence_label"] = "SYNTHETIC_TEST_ONLY_NOT_CURRENT_MARKET"
            return values

    from futures_agent_os.agent_orchestration.owner_research import OwnerResearchProjection

    projector = OwnerResearchProjection(
        account_id=intent.plan.account_id,
        decision_scope="test",
        strategy_ref="strategy:test",
        constitution=current[0].constitution,
    )
    owner = InternalOwner(
        repo,
        store,
        LabelledSyntheticResearch(db, owner_projection=projector)
        if complete
        else SourceQuoteReader(db, owner_projection=projector),
        transport,
        expert_coordinator=coordinator,
        plan_owner=planowner,
        full_phase=full,
        account_id=intent.plan.account_id,
        decision_scope="test",
        strategy_ref="strategy:test",
    )
    event = replace(
        _event(now), account_id=str(intent.plan.account_id), decision_scope="test", instrument=intent.plan.instrument
    )
    workflow = build_shadow_workflow(repo, owner)
    run = workflow.trigger(TriggerOrigin.SCHEDULE, event.key, event.payload())
    finished = workflow.run(run.run_id, "internal-real-source", lease_seconds=600)
    store.finalize(finished)
    exported = store.shadow_decision(finished)
    assert exported["record_type"] == "INTERNAL_SIMULATION_EPISODE"
    if complete:
        assert exported["result"]["internal_runtime"]["outcome"] == "RESOLVED", exported["result"]["internal_runtime"]
        assert len(exported["side_effects"]) == 1
    else:
        assert exported["side_effects"] == []
    assert "Internal simulation owner" in exported["result"]["summary"]
    assert "main_select" in transport003.calls
    with db.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM agent_shadow.expert_trace WHERE run_id=:run"), {"run": run.run_id}
            ).scalar_one()
            > 0
        )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == int(complete)


def test_expired_workflow_cannot_create_order_despite_live_producer(setup):
    from datetime import datetime, UTC, timedelta
    from futures_agent_os.agent_orchestration.v3_durable import PostgresAutonomyWorkflowRepository, TriggerOrigin

    db, runtime, intent, current, _ = setup
    move(db, intent)
    repo = PostgresAutonomyWorkflowRepository(db)
    from futures_agent_os.agent_orchestration.arch_shadow import build_shadow_workflow, ShadowOwner, ShadowStore

    workflow = build_shadow_workflow(repo, ShadowOwner(repo, ShadowStore(db), None, None))
    run = workflow.trigger(TriggerOrigin.SYSTEM, "arch007:expired:" + str(intent.plan.plan_id), {})
    leased = repo.claim(run.run_id, "old-worker", lease_seconds=1, now=datetime.now(UTC) - timedelta(seconds=5))
    result = runtime.submit(
        "expired-workflow",
        intent,
        now=current[0].market.as_of,
        producer_claim=claim(db, intent),
        workflow_fence={"run_id": run.run_id, "lease_owner": "old-worker", "fencing_token": leased.fencing_token},
    )
    assert result["outcome"] == "REJECT" and result["reason"] == "WORKFLOW_FENCE_STALE"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_old_queued_proposal_and_replayed_enqueue_never_refresh_generation(setup):
    from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor

    db, _, intent, current, _ = setup
    move(db, intent, producer=LEGACY_PRODUCER)
    with db.begin() as c:
        OperatorPort().submit(
            c, "proposal.submit", "old:queued", {"strategy_version": "grok-bot-discretionary-v1", "action": "OPEN"}
        )
        frozen = c.execute(
            text("SELECT producer_claim FROM fao.grok_operator_command WHERE request_id='old:queued'")
        ).scalar_one()
    move(db, intent, 1, "new")
    with db.begin() as c:
        OperatorPort().submit(
            c, "proposal.submit", "old:queued", {"strategy_version": "grok-bot-discretionary-v1", "action": "OPEN"}
        )
        assert (
            c.execute(
                text("SELECT producer_claim FROM fao.grok_operator_command WHERE request_id='old:queued'")
            ).scalar_one()
            == frozen
        )
        OperatorProcessor(constitution=current[0].constitution).process_pending(c)
        row = c.execute(text("SELECT * FROM fao.grok_operator_command WHERE request_id='old:queued'")).mappings().one()
        assert row["status"] == "FAILED" and row["error_code"] == "PRODUCER_FENCED"
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_internal_config_failure_with_position_keeps_hard_protection_running(setup):
    from futures_agent_os.adapters.internal_deployment import fail_closed_internal_startup
    from arch004_market_fixture import _market, at

    db, runtime, intent, current, _ = setup
    move(db, intent)
    result = runtime.submit(
        "before-config-failure", intent, now=current[0].market.as_of, producer_claim=claim(db, intent)
    )
    assert result["outcome"] == "RESOLVED"
    later = _market(at(15), at(16), same_rule_as=current[0].market)
    assert runtime.market_event(later, now=later.as_of)
    failure = fail_closed_internal_startup(db, ValueError("invalid profile configuration"))
    assert failure["capture_protection"] == "CONTINUES" and failure["new_open"] == "PAUSED"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 1
        assert c.execute(text("SELECT paused FROM fao.grok_operator_control")).scalar_one()
        assert c.execute(text("SELECT generation FROM fao.arch_producer_binding")).scalar_one() == 2
    stop = _market(at(17), at(18), bid="5980", ask="5981", same_rule_as=current[0].market)
    assert runtime.market_event(stop, now=stop.as_of)
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
