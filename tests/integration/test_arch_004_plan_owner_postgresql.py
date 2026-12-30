"""ARCH004 disposable PostgreSQL full intent to canonical owner acceptance."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.arch_plan_runtime import (
    ExecutionFacts,
    IsolatedPlanRuntime,
    CanonicalExecutionFactsReader,
)
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.decision import TradePlan, TradeDirection, TradeAction, ProtectionIntent
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from test_grok_002_simulation_postgresql import db as simulation_db  # noqa: F401
from arch004_market_fixture import _market, at, reset_clock

pytestmark = pytest.mark.skipif(not os.environ.get("FAO_DATABASE_URL"), reason="requires disposable ARCH004 PostgreSQL")


def _authorities(
    engine: object, market, account, strategy_ref="strategy:test"
) -> tuple[object, object, object, object, object, object, object]:
    """Create one DB-backed AUTONOMOUS_SIMULATION plan and its authorities."""
    from futures_agent_os.decision import (
        ApprovalAction,
        AutonomyMode,
        AutonomyModeBinding,
        BindingStatus,
        MandateScope,
        MandateStatus,
        ProtectionIntent,
        SimulationAutonomyMandate,
        TradeAction,
        TradeDirection,
        TradePlan,
    )
    from futures_agent_os.portfolio_risk import RiskConstitution
    from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256

    now_dt = market.as_of.value
    now = RecordedAt.from_datetime(now_dt)
    created = RecordedAt.from_datetime(now_dt - timedelta(minutes=1))
    expires = RecordedAt.from_datetime(now_dt + timedelta(minutes=20))
    plan = TradePlan(
        EntityId.new("trade_plan"),
        account,
        market.rule_resolution.rule.instrument.reference_id,
        strategy_ref,
        TradeAction.OPEN,
        TradeDirection.LONG,
        Decimal("2"),
        Decimal("100"),
        ProtectionIntent(Decimal("95"), Decimal("50"), created_at=created),
        "support holds",
        "support breaks",
        (canonical_sha256({"evidence": "fixture"}),),
        "snapshot:v2",
        expires,
        created_at=created,
    )
    scope = MandateScope(
        account,
        (market.rule_resolution.rule.instrument.reference_id,),
        (strategy_ref,),
        ("DAY",),
        frozenset({ApprovalAction.OPEN}),
        Decimal("20"),
        "risk://v2",
        "notify://v2",
        "escalate://v2",
    )
    mandate = SimulationAutonomyMandate(
        EntityId.new("mandate"), 1, MandateStatus.ACTIVE, scope, expires, created, "user:owner"
    )
    binding = AutonomyModeBinding(
        EntityId.new("mode_binding"),
        1,
        AutonomyMode.AUTONOMOUS_SIMULATION,
        BindingStatus.ACTIVE,
        account,
        mandate.mandate_id,
        1,
        canonical_sha256({"run": "fixture"}),
        expires,
        created,
        scope.sha256,
        "scan://v2",
        "universe://v2",
        "qualified://v2",
        "INITIAL_BINDING",
        "user:owner",
        "evidence://binding",
    )
    constitution = RiskConstitution(
        "risk://v2",
        1,
        canonical_sha256({"constitution": "fixture"}),
        Decimal("1000"),
        Decimal("1000000"),
        Decimal("20"),
        Decimal("0.1"),
    )
    # SQL's typed scope uses the UUID account value.  The domain scope hash is
    # still carried unchanged, so every cross-fact hash binding remains exact.
    raw_scope = {
        "account_id": str(account.value),
        "instruments": [market.rule_resolution.rule.instrument.reference_id],
        "strategies": [strategy_ref],
        "sessions": ["DAY"],
        "actions": ["OPEN"],
        "quantity_ceiling": "20",
    }
    with engine.begin() as connection:  # type: ignore[attr-defined]
        connection.execute(
            text("""INSERT INTO fao.simulation_autonomy_mandate
                (mandate_id,version,status,simulation_account_id,environment,scope,scope_sha256,
                 risk_policy_ref,notification_policy_ref,escalation_policy_ref,expires_at,recorded_by,authority_sha256,created_at)
                VALUES (:mandate,1,'ACTIVE',:account,'test',CAST(:scope AS jsonb),:scope_hash,
                        'risk://v2','notify://v2','escalate://v2',:expires,'user:owner',:authority,:created)"""),
            {
                "mandate": mandate.mandate_id.value,
                "account": account.value,
                "scope": json.dumps(raw_scope),
                "scope_hash": scope.sha256,
                "expires": expires.value,
                "authority": mandate.authorization_hash,
                "created": created.value,
            },
        )
        connection.execute(
            text("""INSERT INTO fao.autonomy_mode_binding
                (binding_id,version,mode,binding_status,account_id,mandate_id,mandate_version,run_versions_sha256,
                 binding_sha256,scope_snapshot,scope_sha256,qualified_artifact_ref,expires_at,recorded_at,
                 scan_policy_ref,universe_policy_ref,transition_reason,transition_actor,evidence_ref)
                VALUES (:binding,1,'AUTONOMOUS_SIMULATION','ACTIVE',:account,:mandate,1,:runs,:binding_hash,
                        CAST(:scope AS jsonb),:scope_hash,'qualified://v2',:expires,:created,
                        'scan://v2','universe://v2','INITIAL_BINDING','user:owner','evidence://binding')"""),
            {
                "binding": binding.binding_id.value,
                "account": account.value,
                "mandate": mandate.mandate_id.value,
                "runs": binding.run_versions_hash,
                "binding_hash": binding.binding_hash,
                "scope": json.dumps(raw_scope),
                "scope_hash": scope.sha256,
                "expires": expires.value,
                "created": created.value,
            },
        )
        connection.execute(
            text("""INSERT INTO fao.autonomy_health_permit
                (account_id,environment_policy_ref,permits,valid_until_at,recorded_at)
                VALUES (:account,'environment://simulation-only',TRUE,:expires,:created)"""),
            {"account": account.value, "expires": expires.value, "created": created.value},
        )
        connection.execute(
            text("""INSERT INTO fao.risk_budget_authority
                (account_id,constitution_ref,constitution_version,constitution_sha256,ceiling)
                VALUES (:account,:constitution,1,:constitution_hash,1000)"""),
            {
                "account": account.value,
                "constitution": constitution.ref,
                "constitution_hash": constitution.content_hash,
            },
        )
    return plan, mandate, binding, constitution, now, expires, account


def _approve(db, intent):
    from futures_agent_os.agent_orchestration.full_plan_reviews import record_full_plan_review

    refs = tuple("review:" + str(EntityId.new("artifact")) for _ in range(3))
    intent = replace(intent, critic_ref=refs[0], portfolio_ref=refs[1], risk_analysis_ref=refs[2])
    with db.begin() as c:
        for role, ref in zip(("pre_trade_critic", "portfolio", "risk"), refs, strict=True):
            record_full_plan_review(
                c,
                artifact_ref=ref,
                content={
                    "schema_version": "arch-full-plan-review/1",
                    "role": role,
                    "subject_sha256": intent.review_subject,
                    "plan_sha256": intent.plan.plan_hash,
                    "verdict": "PASS",
                    "severity": "LOW",
                    "unresolved": [],
                    "source_refs": list(intent.plan.evidence_refs),
                    "producer_run_ref": "synthetic:" + str(EntityId.new("agent_run")),
                    "model": "SYNTHETIC_NO_MODEL_CALL",
                    "effort": "NONE",
                    "prompt_version": "arch004-review-fixture/1",
                    "created_at": intent.plan.created_at.to_dict()["recorded_at"],
                    "expires_at": intent.plan.expires_at.to_dict()["recorded_at"],
                },
            )
    return intent


@pytest.fixture
def setup(request):
    db = request.getfixturevalue("simulation_db")
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.arch_trade_intent"))
        c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
        c.execute(text("DELETE FROM fao.arch_risk_reduction"))
        c.execute(
            text("""INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id)
            VALUES(TRUE,false,CURRENT_TIMESTAMP,'arch004-test') ON CONFLICT(singleton)
            DO UPDATE SET paused=false,stop_token=NULL""")
        )
    reset_clock()
    initial = _market(at(13), at(14))
    account = EntityId.new("simulation_account")
    sim = PersistentSimulation()
    with db.begin() as c:
        sim.initialize(c, account, initial.as_of)
        sim.consume_snapshot(c, initial, initial.as_of)
    _, mandate, binding, constitution, now, expires, _ = _authorities(db, initial, account)
    plan = TradePlan(
        EntityId.new("trade_plan"),
        account,
        initial.rule_resolution.rule.instrument.reference_id,
        "strategy:test",
        TradeAction.OPEN,
        TradeDirection.LONG,
        Decimal("4"),
        Decimal("6001"),
        ProtectionIntent(Decimal("5990"), Decimal("1000"), created_at=now),
        "support holds",
        "support breaks",
        (initial.expected_content_sha256,),
        "sha256:" + initial.expected_content_sha256,
        expires,
        created_at=now,
    )
    intent = FullTradeIntent(
        plan,
        Decimal("5990"),
        Decimal("6010"),
        Decimal("1000"),
        plan.plan_hash,
        "critic:pass-v1",
        "portfolio:pass-v1",
        "risk:pass-v1",
        ThesisInvalidationSpec("bid", "LT", Decimal("5995")),
    )
    intent = _approve(db, intent)
    facts = ExecutionFacts(initial, mandate, binding, constitution, True, True, "DAY")
    current = [facts]

    def read_current(c, t):
        facts = current[0]
        return CanonicalExecutionFactsReader(
            market_reader=lambda c, t: facts.market,
            mandate=facts.mandate,
            binding=facts.binding,
            constitution=facts.constitution,
            qualified_run_versions=frozenset({facts.binding.run_versions_hash}) if facts.qualified else frozenset(),
        )(c, t)

    runtime = IsolatedPlanRuntime(db, read_facts=read_current)
    yield db, runtime, intent, current, sim
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.arch_trade_intent"))
        c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
        c.execute(text("DELETE FROM fao.arch_risk_reduction"))


def test_full_plan_real_durable_chain_fill_ledger_restart(setup):
    db, runtime, intent, current, sim = setup
    now = current[0].market.as_of
    result = runtime.submit("full", intent, now=now)
    assert result["outcome"] == "RESOLVED", result["reason"]
    assert result["resolved"]["protection"]["stop_price"] == "5990"
    assert Decimal(result["resolved"]["quantity"]) <= intent.plan.quantity
    with db.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.autonomy_gate_receipt WHERE plan_id=:id"),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == 1
        )
    restart = IsolatedPlanRuntime(
        db,
        read_facts=lambda c, t: (_ for _ in ()).throw(AssertionError("retry must recover")),
        verify_specialists=lambda c, i: False,
    )
    assert restart.submit("full", intent, now=now)["order_id"] == result["order_id"]
    later = _market(at(15), at(16), same_rule_as=current[0].market)
    fills = runtime.market_event(later, now=later.as_of)
    assert len(fills) == 1
    assert runtime.market_event(later, now=later.as_of) == ()
    stop = _market(at(17), at(18), bid="5988", ask="5990", same_rule_as=later)
    assert len(runtime.market_event(stop, now=stop.as_of)) == 1
    with db.begin() as c:
        state = sim.state(c)
        assert state.positions == () and state.conservation_residual == 0
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == 3
        assert result["execution_facts"]["canonical_submission"]["risk"]["max_loss"] == "165.0"
        evidence_dir = os.environ.get("FAO_ARCH004_EVIDENCE_DIR")
        if evidence_dir:
            from pathlib import Path

            target = Path(evidence_dir)
            target.mkdir(parents=True, exist_ok=True)
            payload = {
                "scope": "ISOLATED_SYNTHETIC_CURRENT_PIT_NO_MODEL_CALL_NO_REAL_ROUTING",
                "request": dict(result),
                "state": {
                    "cash": str(state.cash),
                    "fees": str(state.fees),
                    "realized_pnl": str(state.realized_pnl),
                    "conservation_residual": str(state.conservation_residual),
                },
            }
            for name in ("grok_simulation_order", "grok_simulation_fill", "grok_simulation_ledger"):
                payload[name] = [dict(row) for row in c.execute(text(f"SELECT * FROM fao.{name}")).mappings()]
            for name in ("authorization_basis", "risk_budget_reservation", "autonomy_gate_receipt"):
                payload[name] = [
                    dict(row)
                    for row in c.execute(
                        text(f"SELECT * FROM fao.{name} WHERE plan_id=:id"), {"id": intent.plan.plan_id.value}
                    ).mappings()
                ]
            (target / "canonical-owner-chain.json").write_text(json.dumps(payload, indent=2, default=str) + "\n")


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("unsupported", "UNREPRESENTABLE"),
        ("stale", "stale"),
        ("critic", "SPECIALIST"),
        ("stop_tick", "OFF_TICK"),
        ("band", "ENTRY_CONDITION"),
        ("health", "HEALTH_BLOCKED"),
        ("scope", "SCOPE_MISMATCH"),
        ("pause", "pause"),
        ("risk", "RISK_NOT_APPROVED"),
    ],
)
def test_rejected_requests_retain_requested_without_authorization_or_order(setup, fault, reason):
    db, runtime, intent, current, sim = setup
    now = current[0].market.as_of
    if fault == "unsupported":
        intent = replace(intent, protection_kind="ARBITRARY_MODEL_TEXT")
    elif fault == "stale":
        now = RecordedAt.from_datetime(now.value + timedelta(seconds=31))
    elif fault == "critic":
        intent = replace(intent, critic_plan_hash="0" * 64)
    elif fault == "stop_tick":
        plan = replace(intent.plan, protection=replace(intent.plan.protection, stop_price=Decimal("5990.5")))
        intent = replace(intent, plan=plan, critic_plan_hash=plan.plan_hash)
    elif fault == "band":
        intent = replace(intent, entry_lower=Decimal("6002"), entry_upper=Decimal("6003"))
    elif fault == "health":
        with db.begin() as c:
            c.execute(
                text("UPDATE fao.autonomy_health_permit SET permits=false WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
    elif fault == "scope":
        plan = replace(intent.plan, strategy_ref="strategy:unapproved")
        intent = replace(intent, plan=plan, critic_plan_hash=plan.plan_hash)
    elif fault == "pause":
        with db.begin() as c:
            c.execute(text("UPDATE fao.grok_operator_control SET paused=true WHERE singleton"))
    elif fault == "risk":
        current[0] = replace(current[0], constitution=replace(current[0].constitution, kill_switch=True))
    if fault != "critic":
        intent = _approve(db, intent)
    result = runtime.submit("failure", intent, now=now)
    assert result["outcome"] in {"REJECT", "DEFER"} and reason in result["reason"], result
    assert result["requested"] == json.loads(json.dumps(intent.payload()))
    with db.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.autonomy_gate_receipt WHERE plan_id=:id"),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == 0
        )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.risk_budget_reservation WHERE plan_id=:id"),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == 0
        )
    assert runtime.submit("failure", intent, now=now)["outcome"] == result["outcome"]


def test_concurrent_duplicate_and_conflicting_keys_are_exactly_once(setup):
    db, runtime, intent, current, sim = setup
    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(
            executor.map(lambda _: runtime.submit("parallel", intent, now=current[0].market.as_of), range(4))
        )
    assert {r["outcome"] for r in results} == {"RESOLVED"}
    assert len({r["order_id"] for r in results}) == 1
    with pytest.raises(ValueError, match="different full intent"):
        runtime.submit("parallel", replace(intent, target_risk=Decimal("999")), now=current[0].market.as_of)
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.autonomy_gate_receipt WHERE plan_id=:id AND receipt_status='CONSUMED'"),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == 1
        )


def test_account_limit_race_and_failed_admission_roll_back_canonical_effects(setup):
    db, runtime, intent, current, sim = setup
    otherplan = replace(intent.plan, plan_id=EntityId.new("trade_plan"))
    other = _approve(db, replace(intent, plan=otherplan, critic_plan_hash=otherplan.plan_hash))
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(runtime.submit, key, item, now=current[0].market.as_of)
            for key, item in (("race-a", intent), ("race-b", other))
        ]
        results = [f.result() for f in futures]
    assert sorted(r["outcome"] for r in results) == ["REJECT", "RESOLVED"]
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
        rejected_id = intent.plan.plan_id if results[0]["outcome"] == "REJECT" else other.plan.plan_id
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.authorization_basis WHERE plan_id=:id"), {"id": rejected_id.value}
            ).scalar_one()
            == 0
        )


def _opened(setup):
    db, runtime, intent, current, sim = setup
    assert runtime.submit("opened", intent, now=current[0].market.as_of)["outcome"] == "RESOLVED"
    later = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(later, now=later.as_of)) == 1
    current[0] = replace(current[0], market=later)
    with db.connect() as c:
        return dict(c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one())


def test_risk_reduction_t4_safe_expected_version_monotonic_and_restart(setup):
    from futures_agent_os.decision.risk_reduction import RiskReductionRequest, ProtectionTriggerKind

    db, runtime, intent, current, sim = setup
    lot = _opened(setup)
    now = current[0].market.as_of
    request = RiskReductionRequest(
        EntityId.new("reduction_request"),
        EntityId("position_lot", lot["lot_id"]),
        lot["position_version"],
        lot["quantity"],
        Decimal("5995"),
        ProtectionTriggerKind.TRAILING_STOP,
        "tighten",
        now,
        source_ref="agent:semantic-observation-v1",
    )
    result = runtime.submit_reduction(request, market=current[0].market, now=now)
    assert result["outcome"] == "VALIDATED"
    assert runtime.submit_reduction(request, market=current[0].market, now=now)["action"] == result["action"]
    stale = replace(
        request, request_id=EntityId.new("reduction_request"), idempotency_key="stale", target_quantity=Decimal(0)
    )
    assert runtime.submit_reduction(stale, market=current[0].market, now=now)["outcome"] == "STALE"
    loosen = replace(
        request,
        request_id=EntityId.new("reduction_request"),
        idempotency_key="loosen",
        expected_position_version=2,
        target_stop_price=Decimal("5990"),
    )
    assert runtime.submit_reduction(loosen, market=current[0].market, now=now)["reason"] == "PROTECTION_RELAXATION"
    increase = replace(
        loosen,
        request_id=EntityId.new("reduction_request"),
        idempotency_key="increase",
        target_quantity=lot["quantity"] + 1,
    )
    assert runtime.submit_reduction(increase, market=current[0].market, now=now)["reason"] == "EXPOSURE_INCREASE"
    with pytest.raises(ValueError, match="different intent"):
        runtime.submit_reduction(replace(request, target_stop_price=Decimal("5996")), market=current[0].market, now=now)
    with db.begin() as c:
        c.execute(text("UPDATE fao.grok_operator_control SET paused=true WHERE singleton"))
    # Existing tightened stop remains active with new runtime and no specialist/model ports.
    restart = IsolatedPlanRuntime(db, read_facts=lambda c, t: None, verify_specialists=lambda c, i: False)
    crossing = _market(at(17), at(18), bid="5994", ask="5996", same_rule_as=current[0].market)
    assert len(restart.market_event(crossing, now=crossing.as_of)) == 1
    with db.begin() as c:
        assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0


@pytest.mark.parametrize("kind", ["MARKET", "CLOCK"])
def test_thesis_watch_event_proposes_canonical_close_then_future_quote_executes(setup, kind):
    db, runtime, intent, current, sim = setup
    lot = _opened(setup)
    source = _market(at(17), at(18), bid="5994", ask="5996", same_rule_as=current[0].market)
    if kind == "MARKET":
        assert runtime.market_event(source, now=source.as_of) == ()
        runtime.market_event(source, now=source.as_of)
    else:
        runtime.clock_event(source, now=source.as_of, event_ref="clock:tick-v1")
        runtime.clock_event(source, now=source.as_of, event_ref="clock:tick-v1")
    with db.connect() as c:
        command = c.execute(text("SELECT * FROM fao.arch_risk_reduction")).mappings().one()
        assert command["outcome"] == "VALIDATED"
        assert command["request"]["expected_position_version"] == lot["position_version"]
        assert command["request"]["target_quantity"] == "0"
        assert c.execute(text("SELECT quantity FROM fao.grok_simulation_lot")).scalar_one() == lot["quantity"]
    later = _market(at(19), at(20), bid="5994", ask="5996", same_rule_as=source)
    assert len(runtime.market_event(later, now=later.as_of)) == 1
    with db.begin() as c:
        assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0


def test_fill_cannot_exceed_requested_risk_or_entry_band(setup):
    db, runtime, intent, current, sim = setup
    intent = _approve(db, replace(intent, target_risk=Decimal("165")))
    assert runtime.submit("riskcap", intent, now=current[0].market.as_of)["outcome"] == "RESOLVED"
    # Absolute stop 5990 remains; 6002 would imply 180 of loss, above requested 165.
    gap = _market(at(15), at(16), bid="6000", ask="6002", same_rule_as=current[0].market)
    assert runtime.market_event(gap, now=gap.as_of) == ()
    with db.begin() as c:
        assert c.execute(text("SELECT status FROM fao.grok_simulation_order")).scalar_one() == "CANCELLED"
        assert sim.state(c).positions == ()


def test_fresh_execution_facts_preserve_original_research_and_requested_values(setup):
    db, runtime, intent, current, sim = setup
    research = intent.plan.to_dict()
    fresh_now = RecordedAt.from_datetime(datetime.now(current[0].market.as_of.value.tzinfo))
    newer = _market(
        RecordedAt.from_datetime(fresh_now.value - timedelta(milliseconds=10)),
        fresh_now,
        bid="5997",
        ask="5999",
        same_rule_as=current[0].market,
    )
    current[0] = replace(current[0], market=newer)
    result = runtime.submit("refresh", intent, now=newer.as_of)
    assert result["outcome"] == "RESOLVED", result["reason"]
    assert result["requested"]["plan"] == json.loads(json.dumps(research))
    assert Decimal(result["resolved"]["entry_price"]) == Decimal("5999")
    assert result["resolved"]["protection"]["stop_price"] == "5990"
    assert result["resolved"]["evidence_refs"] == list(intent.plan.evidence_refs)
    assert result["execution_facts"]["snapshot"] == newer.expected_content_sha256
    assert result["resolved"]["snapshot_ref"] != result["requested"]["plan"]["snapshot_ref"]


def test_crash_after_canonical_submission_and_owner_admission_rolls_back_then_restart(setup):
    db, runtime, intent, current, sim = setup
    actual = runtime.simulation.accept_proposal

    def crash(*args, **kwargs):
        actual(*args, **kwargs)
        raise RuntimeError("injected process failure after real owner SQL")

    runtime.simulation.accept_proposal = crash
    with pytest.raises(RuntimeError, match="injected"):
        runtime.submit("crash", intent, now=current[0].market.as_of)
    with db.connect() as c:
        for table in ("authorization_basis", "risk_budget_reservation", "autonomy_gate_receipt"):
            assert (
                c.execute(
                    text(f"SELECT count(*) FROM fao.{table} WHERE plan_id=:id"), {"id": intent.plan.plan_id.value}
                ).scalar_one()
                == 0
            )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert c.execute(text("SELECT count(*) FROM fao.arch_trade_intent")).scalar_one() == 0
    runtime.simulation = PersistentSimulation()
    first = runtime.submit("crash", intent, now=current[0].market.as_of)
    assert first["outcome"] == "RESOLVED"
    assert runtime.submit("same-plan-new-key", intent, now=current[0].market.as_of)["order_id"] == first["order_id"]
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1


@pytest.mark.parametrize("exit_kind", ["TAKE_PROFIT", "TIME"])
def test_declared_exits_are_owner_enforced_without_agent(setup, exit_kind):
    db, runtime, intent, current, sim = setup
    protection = replace(
        intent.plan.protection,
        take_profit_price=Decimal("6005") if exit_kind == "TAKE_PROFIT" else None,
        time_limit_at=RecordedAt.from_datetime(at(14).value + timedelta(seconds=3)) if exit_kind == "TIME" else None,
    )
    plan = replace(intent.plan, protection=protection)
    intent = _approve(db, replace(intent, plan=plan, critic_plan_hash=plan.plan_hash))
    assert runtime.submit("exit", intent, now=current[0].market.as_of)["outcome"] == "RESOLVED"
    opening = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(opening, now=opening.as_of)) == 1
    exit_quote = _market(at(19), at(20), bid="6005", ask="6007", same_rule_as=opening)
    assert len(runtime.market_event(exit_quote, now=exit_quote.as_of)) == 1
    with db.begin() as c:
        assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0


def test_bounded_json_port_requires_full_phase_and_persisted_exact_economic_reviews(setup):
    db, runtime, intent, current, sim = setup
    now = current[0].market.as_of
    assert (
        runtime.submit_payload("candidate", {"candidate_ready": True}, now=now)["reason"] == "FULL_PLAN_PHASE_REQUIRED"
    )
    changed = replace(intent, target_risk=Decimal("999"))
    runtime.verify_specialists = lambda c, i: True
    rejected = runtime.submit("unreviewed-economic-change", changed, now=now)
    assert rejected["outcome"] == "DEFER" and "SPECIALIST" in rejected["reason"]
    validplan = replace(intent.plan, plan_id=EntityId.new("trade_plan"))
    valid = _approve(db, replace(intent, plan=validplan, critic_plan_hash=validplan.plan_hash))
    payload = json.loads(json.dumps(valid.payload()))
    result = runtime.submit_payload("json-full", payload, now=now)
    assert result["outcome"] == "RESOLVED", result["reason"]
    with db.connect() as c:
        order = c.execute(text("SELECT * FROM fao.grok_simulation_order")).mappings().one()
        from futures_agent_os.accounting_settlement.persistent_simulation import _order
        from futures_agent_os.decision.postgres_repository import PostgresAutonomyRepository
        from futures_agent_os.decision.submit_trade_plan import SubmitTradePlanService

        completed = PostgresAutonomyRepository().load_completed_submission(
            c,
            plan_id=validplan.plan_id.value,
            plan_version=validplan.version,
            plan_sha256=result["resolved"] and TradePlan.hydrate(result["resolved"]).plan_hash,
        )
        canonical = SubmitTradePlanService._recovered_order(completed.order_payload)
        assert _order(order).execution_plan_id == canonical.execution_plan_id
        assert _order(order).order_id == canonical.order_id
        reservation = (
            c.execute(
                text("SELECT worst_case_loss,margin FROM fao.risk_budget_reservation WHERE plan_id=:id"),
                {"id": validplan.plan_id.value},
            )
            .mappings()
            .one()
        )
        assert reservation["worst_case_loss"] == Decimal("165")
        assert reservation["margin"] == Decimal("6001") * Decimal("15") * Decimal("0.12")


def test_execution_reader_reloads_revoked_sql_authority_before_any_new_risk(setup):
    db, runtime, intent, current, sim = setup
    with db.begin() as c:
        c.execute(
            text("UPDATE fao.autonomy_mode_binding SET binding_status='SUPERSEDED' WHERE binding_id=:id"),
            {"id": current[0].binding.binding_id.value},
        )
    result = runtime.submit("expired-mode", intent, now=current[0].market.as_of)
    assert result["outcome"] == "DEFER" and result["reason"] == "EXECUTION_FACTS_UNAVAILABLE"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_concurrent_position_commands_have_one_validated_expected_version(setup):
    from futures_agent_os.decision.risk_reduction import RiskReductionRequest, ProtectionTriggerKind

    db, runtime, intent, current, sim = setup
    lot = _opened(setup)
    commands = [
        RiskReductionRequest(
            EntityId.new("reduction_request"),
            EntityId("position_lot", lot["lot_id"]),
            1,
            lot["quantity"],
            Decimal(stop),
            ProtectionTriggerKind.TRAILING_STOP,
            f"version-race:{stop}",
            current[0].market.as_of,
            source_ref="thesis:concurrent-proposals",
        )
        for stop in ("5991", "5992")
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda request: runtime.submit_reduction(
                    request, market=current[0].market, now=current[0].market.as_of
                ),
                commands,
            )
        )
    assert sorted(r["outcome"] for r in results) == ["STALE", "VALIDATED"]


@pytest.mark.parametrize("exit_kind", ["THESIS", "STOP", "TAKE_PROFIT", "TIME"])
def test_partial_open_exit_cancels_remaining_plan_before_any_refill(setup, exit_kind):
    from futures_agent_os.accounting_settlement.persistent_simulation import ContinuousSimulationConfig
    from futures_agent_os.decision.risk_reduction import RiskReductionRequest, ProtectionTriggerKind
    from futures_agent_os.shared_kernel import canonical_sha256

    db, runtime, intent, current, sim = setup
    # Explicit owner configuration on this disposable account only, so a
    # four-lot plan can genuinely partial-fill one lot before it exits.
    config = ContinuousSimulationConfig(maximum_lots_per_contract=Decimal(4))
    with db.begin() as c:
        c.execute(
            text("UPDATE fao.grok_simulation_account SET config=CAST(:config AS jsonb),config_sha256=:hash"),
            {"config": json.dumps(config.payload()), "hash": canonical_sha256(config.payload())},
        )
    if exit_kind in {"TAKE_PROFIT", "TIME"}:
        protection = replace(
            intent.plan.protection,
            take_profit_price=Decimal("6005") if exit_kind == "TAKE_PROFIT" else None,
            time_limit_at=RecordedAt.from_datetime(at(14).value + timedelta(seconds=3))
            if exit_kind == "TIME"
            else None,
        )
        plan = replace(intent.plan, protection=protection)
        intent = _approve(db, replace(intent, plan=plan, critic_plan_hash=plan.plan_hash))
    result = runtime.submit("partial-plan", intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED" and Decimal(result["resolved"]["quantity"]) == 4, result
    opening = _market(at(15), at(16), same_rule_as=current[0].market, ask_size="1")
    assert len(runtime.market_event(opening, now=opening.as_of)) == 1
    with db.connect() as c:
        lot = dict(c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one())
        assert (
            c.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE order_id=:id"), {"id": result["order_id"]}
            ).scalar_one()
            == "PARTIALLY_FILLED"
        )
    if exit_kind == "THESIS":
        request = RiskReductionRequest(
            EntityId.new("reduction_request"),
            EntityId("position_lot", lot["lot_id"]),
            lot["position_version"],
            Decimal(0),
            None,
            ProtectionTriggerKind.THESIS_INVALIDATION,
            "close-partial",
            opening.as_of,
            source_ref="thesis:invalidated-plan-v1",
        )
        assert runtime.submit_reduction(request, market=opening, now=opening.as_of)["outcome"] == "VALIDATED"
    bid, ask = {
        "THESIS": ("5994", "5996"),
        "STOP": ("5989", "6001"),
        "TAKE_PROFIT": ("6005", "6007"),
        "TIME": ("5999", "6001"),
    }[exit_kind]
    closing = _market(at(19), at(20), bid=bid, ask=ask, same_rule_as=opening)
    fills = runtime.market_event(closing, now=closing.as_of)
    assert len(fills) == 1 and fills[0].direction is TradeDirection.SHORT
    another = _market(at(21), at(22), same_rule_as=closing)
    assert runtime.market_event(another, now=another.as_of) == ()
    with db.begin() as c:
        state = sim.state(c)
        assert (
            state.positions == ()
            and state.pending_orders == 0
            and state.margin == 0
            and state.conservation_residual == 0
        )
        source = (
            c.execute(text("SELECT * FROM fao.grok_simulation_order WHERE order_id=:id"), {"id": result["order_id"]})
            .mappings()
            .one()
        )
        assert source["status"] == "CANCELLED" and source["filled_quantity"] == 1
        assert "CANCELS_REMAINING_OPEN" in source["cancel_reason"]
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM fao.risk_budget_reservation WHERE plan_id=:id AND reservation_status='HELD'"
                ),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == 0
        )
