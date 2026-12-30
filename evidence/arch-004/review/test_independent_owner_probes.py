"""Independent ARCH004 owner probes; synthetic facts, real canonical PostgreSQL effects."""

import sys
import json
from pathlib import Path
from dataclasses import replace
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_arch_004_plan_owner_postgresql import setup as _owner_setup, _approve, _opened  # noqa: E402
from test_grok_002_simulation_postgresql import db as simulation_db  # noqa: E402,F401
from arch004_market_fixture import _market, at  # noqa: E402
from futures_agent_os.decision import TradeDirection  # noqa: E402
from futures_agent_os.shared_kernel import EntityId, canonical_sha256  # noqa: E402
from futures_agent_os.decision.risk_reduction import RiskReductionRequest, ProtectionTriggerKind  # noqa: E402


@pytest.fixture(name="setup")
def owner_setup_fixture(request):
    yield from _owner_setup.__wrapped__(request)


def test_downstream_rejection_rolls_back_canonical_authority(setup, monkeypatch):
    engine, runtime, intent, current, _ = setup

    def reject(*args, **kwargs):
        raise ValueError("INDEPENDENT_DOWNSTREAM_FAILURE")

    monkeypatch.setattr(runtime.simulation, "accept_proposal", reject)
    result = runtime.submit("review-rollback", intent, now=current[0].market.as_of)
    assert result["outcome"] == "REJECT"
    with engine.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.autonomy_gate_receipt WHERE plan_id=:id"),
                {"id": intent.plan.plan_id.value},
            ).scalar_one()
            == 0
        )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_same_plan_new_request_key_does_not_duplicate_order(setup):
    engine, runtime, intent, current, _ = setup
    first = runtime.submit("review-first", intent, now=current[0].market.as_of)
    assert first["outcome"] == "RESOLVED", first["reason"]
    second = runtime.submit("review-second", intent, now=current[0].market.as_of)
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
    assert second["outcome"] in ("RESOLVED", "REJECT")


def test_short_absolute_structure_stop_and_repriced_entry(setup):
    engine, runtime, intent, current, _ = setup
    plan = replace(
        intent.plan,
        direction=TradeDirection.SHORT,
        protection=replace(intent.plan.protection, stop_price=Decimal("6010")),
    )
    intent = replace(intent, plan=plan, critic_plan_hash=plan.plan_hash)
    intent = _approve(engine, intent)
    result = runtime.submit("review-short", intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED", result["reason"]
    assert Decimal(result["resolved"]["entry_price"]) == Decimal("5999.0")
    assert Decimal(result["resolved"]["protection"]["stop_price"]) == Decimal("6010")
    assert result["requested"]["plan"]["entry_price"] == "6001"


def test_structure_off_tick_rejects_without_orders(setup):
    engine, runtime, intent, current, _ = setup
    plan = replace(intent.plan, protection=replace(intent.plan.protection, stop_price=Decimal("5990.1")))
    intent = replace(intent, plan=plan, critic_plan_hash=plan.plan_hash)
    intent = _approve(engine, intent)
    result = runtime.submit("review-offtick", intent, now=current[0].market.as_of)
    assert result["outcome"] == "REJECT"
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_future_fill_outside_requested_risk_budget_is_cancelled(setup):
    engine, runtime, intent, current, sim = setup
    intent = replace(intent, target_risk=Decimal("200"))
    intent = _approve(engine, intent)
    result = runtime.submit("review-budget", intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED", result["reason"]
    market = _market(at(15), at(16), bid="6008", ask="6010", same_rule_as=current[0].market)
    assert runtime.market_event(market, now=market.as_of) == ()
    with engine.connect() as c:
        assert sim.state(c).positions == ()
        assert c.execute(text("SELECT status FROM fao.grok_simulation_order")).scalar_one() == "CANCELLED"


def test_canonical_order_identity_is_the_executed_order_and_ledger_source(setup):
    engine, runtime, intent, current, sim = setup
    result = runtime.submit("review-source-chain", intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED", result["reason"]
    market = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(market, now=market.as_of)) == 1
    with engine.connect() as c:
        order = c.execute(text("SELECT * FROM fao.grok_simulation_order")).mappings().one()
        canonical = c.execute(
            text("SELECT payload FROM fao.domain_event WHERE aggregate_type='Order' AND aggregate_id=:id"),
            {"id": order["order_id"]},
        ).scalar_one()
        assert canonical["order_id"].endswith(str(order["order_id"]))
        assert canonical["plan_id"] == str(intent.plan.plan_id)
        assert EntityId.parse(canonical["execution_plan_id"]).namespace == "execution_plan"
        assert EntityId.parse(canonical["execution_plan_id"]).value == order["execution_plan_id"]
        fill = c.execute(text("SELECT * FROM fao.grok_simulation_fill")).mappings().one()
        assert fill["order_id"] == order["order_id"] == result["order_id"]
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.grok_simulation_ledger WHERE fill_id=:id"), {"id": fill["fill_id"]}
            ).scalar_one()
            >= 1
        )


@pytest.mark.parametrize("field,value", [("target_risk", Decimal("999")), ("entry_upper", Decimal("6009"))])
def test_changing_economic_subject_invalidates_existing_full_plan_reviews(setup, field, value):
    engine, runtime, intent, current, _ = setup
    intent = replace(intent, **{field: value})
    result = runtime.submit("review-subject-change", intent, now=current[0].market.as_of)
    assert result["outcome"] == "DEFER"
    assert "SPECIALIST" in result["reason"]


def test_missing_stored_review_cannot_be_overridden_by_callback(setup):
    engine, runtime, intent, current, _ = setup
    intent = replace(intent, critic_ref="missing:review")
    runtime.verify_specialists = lambda c, i: True
    result = runtime.submit("review-missing", intent, now=current[0].market.as_of)
    assert result["outcome"] == "DEFER"
    assert "SPECIALIST" in result["reason"]


def test_concurrent_reductions_consume_expected_position_version_once(setup):
    engine, runtime, intent, current, _ = setup
    lot = _opened(setup)

    def reduce(key, stop):
        request = RiskReductionRequest(
            EntityId.new("reduction_request"),
            EntityId("position_lot", lot["lot_id"]),
            lot["position_version"],
            lot["quantity"],
            Decimal(stop),
            ProtectionTriggerKind.TRAILING_STOP,
            key,
            current[0].market.as_of,
        )
        return runtime.submit_reduction(request, market=current[0].market, now=current[0].market.as_of)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(reduce, "review-reduce-a", "5995")
        second = pool.submit(reduce, "review-reduce-b", "5996")
        results = [first.result(), second.result()]
    assert sorted(r["outcome"] for r in results) == ["STALE", "VALIDATED"]
    with engine.connect() as c:
        result = c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one()
        assert result["position_version"] == lot["position_version"] + 1
        assert result["quantity"] == lot["quantity"]


def test_close_after_partial_open_cancels_unfilled_source_open(setup):
    engine, runtime, intent, current, sim = setup
    # Isolated test-only config expands partial-fill mechanics; no production authority changes.
    with engine.begin() as c:
        config = c.execute(text("SELECT config FROM fao.grok_simulation_account")).scalar_one()
        config["maximum_lots_per_contract"] = "4"
        c.execute(
            text("UPDATE fao.grok_simulation_account SET config=CAST(:config AS jsonb),config_sha256=:digest"),
            {"config": json.dumps(config), "digest": canonical_sha256(config)},
        )
    assert runtime.submit("review-partial-open", intent, now=current[0].market.as_of)["outcome"] == "RESOLVED"
    opening = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(opening, now=opening.as_of)) == 1
    with engine.connect() as c:
        lot = c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one()
        assert c.execute(text("SELECT status FROM fao.grok_simulation_order")).scalar_one() == "PARTIALLY_FILLED"
    request = RiskReductionRequest(
        EntityId.new("reduction_request"),
        EntityId("position_lot", lot["lot_id"]),
        lot["position_version"],
        Decimal(0),
        None,
        ProtectionTriggerKind.THESIS_INVALIDATION,
        "review-partial-close",
        opening.as_of,
    )
    assert runtime.submit_reduction(request, market=opening, now=opening.as_of)["outcome"] == "VALIDATED"
    later = _market(at(17), at(18), same_rule_as=opening)
    runtime.market_event(later, now=later.as_of)
    with engine.connect() as c:
        assert sim.state(c).positions == ()
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')")
            ).scalar_one()
            == 0
        )
