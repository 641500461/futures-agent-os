"""Ten exact installed contracts through isolated canonical simulation owners.

Reviewed economic rule inputs are real; all quote paths, calendars, plans and
specialist PASS records are explicitly synthetic. No provider or live DB is used.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_FLOOR
import hashlib
import json
import os
from pathlib import Path

import pytest
from sqlalchemy import text, create_engine
from sqlalchemy.engine import make_url

from arch004_market_fixture import _market, at, reset_clock
from test_arch_004_plan_owner_postgresql import _authorities, _approve
from test_grok_002_simulation_postgresql import db as simulation_db  # noqa: F401
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.arch_plan_runtime import CanonicalExecutionFactsReader, IsolatedPlanRuntime
from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument, research_registry
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.agent_orchestration.universe_authority import INSTRUMENTS
from futures_agent_os.decision import ProtectionIntent, TradeAction, TradeDirection, TradePlan
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.reference_market_data import InstrumentRegistry, registry_content_sha256
from futures_agent_os.shared_kernel import EntityId, RecordedAt

RULE_PATH = os.environ.get("TEN_OWNER_RULES")
pytestmark = pytest.mark.skipif(
    not os.environ.get("FAO_DATABASE_URL") or not RULE_PATH,
    reason="dedicated FAO_DATABASE_URL and reviewed TEN_OWNER_RULES required",
)


@pytest.fixture(scope="module")
def reviewed_rules():
    url = make_url(os.environ["FAO_DATABASE_URL"])
    assert url.database == "fao_arch004_shadow_ten_owner_runtime_20261209" and url.query.get("host") == "/tmp"
    now = RecordedAt.from_datetime(datetime.now(UTC))
    aliases = tuple(
        alias
        for key in INSTRUMENTS
        for alias in research_registry(
            parse_instrument(key), RecordedAt.from_datetime(now.value - timedelta(days=1))
        ).aliases
    )
    sha = registry_content_sha256(aliases)
    registry = InstrumentRegistry(EntityId.deterministic("instrument_registry", sha), 1, aliases, sha)
    path = Path(RULE_PATH)
    rules = load_tq_contract_rule_registry(path, instrument_registry=registry, as_of=now)
    by_key = {rule.instrument.reference_id: rule for rule in rules.rules}
    assert set(by_key) == set(INSTRUMENTS)
    return by_key, hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def routing_db(request, reviewed_rules):
    # Database-name assertion above runs before the reused cleaning fixture.
    cleaner = create_engine(os.environ["FAO_DATABASE_URL"])
    with cleaner.begin() as c:
        c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
        c.execute(text("TRUNCATE fao.arch_trade_intent, fao.arch_risk_reduction CASCADE"))
    cleaner.dispose()
    db = request.getfixturevalue("simulation_db")
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.arch_trade_intent"))
        c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
        c.execute(text("DELETE FROM fao.arch_risk_reduction"))
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id) VALUES(TRUE,false,clock_timestamp(),'synthetic-ten-owner-test') ON CONFLICT(singleton) DO UPDATE SET paused=false,stop_token=NULL"
            )
        )
    try:
        yield db
    finally:
        with db.begin() as c:
            c.execute(text("DELETE FROM fao.arch_trade_intent"))
            c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
            c.execute(text("DELETE FROM fao.arch_risk_reduction"))


@pytest.mark.parametrize("instrument", INSTRUMENTS)
def test_reviewed_contract_routes_plan_fill_protection_and_ledger(routing_db, reviewed_rules, instrument):
    db = routing_db
    by_key, rule_sha = reviewed_rules
    rule = by_key[instrument]
    tick = rule.tick_size.amount
    bid = ((rule.price_limits.lower_limit.amount + rule.price_limits.upper_limit.amount) / 2 / tick).to_integral_value(
        rounding=ROUND_FLOOR
    ) * tick
    ask = bid + tick
    stop = ask - 2 * tick
    reset_clock()
    initial = _market(at(13), at(14), bid=str(bid), ask=str(ask), instrument_rule=rule)
    assert initial.rule_resolution.rule == rule
    assert initial.active_observations[0].reference_id == instrument
    account = EntityId.new("simulation_account")
    sim = PersistentSimulation()
    with db.begin() as c:
        sim.initialize(c, account, initial.as_of)
        sim.consume_snapshot(c, initial, initial.as_of)
    _, mandate, binding, constitution, now, expires, _ = _authorities(
        db, initial, account, strategy_ref="grok-bot-discretionary-v1"
    )
    plan = TradePlan(
        EntityId.new("trade_plan"),
        account,
        instrument,
        "grok-bot-discretionary-v1",
        TradeAction.OPEN,
        TradeDirection.LONG,
        Decimal("1"),
        ask,
        ProtectionIntent(stop, Decimal("1000"), created_at=now),
        "SYNTHETIC routing acceptance: exact reviewed contract economics",
        "SYNTHETIC two-tick protective price failure",
        (initial.expected_content_sha256,),
        "sha256:" + initial.expected_content_sha256,
        expires,
        created_at=now,
    )
    intent = _approve(
        db,
        FullTradeIntent(
            plan,
            stop,
            ask + 6 * tick,
            Decimal("1000"),
            plan.plan_hash,
            "synthetic:critic",
            "synthetic:portfolio",
            "synthetic:risk",
            ThesisInvalidationSpec("bid", "LT", stop),
        ),
    )
    current = [initial]

    def facts(c, t):
        return CanonicalExecutionFactsReader(
            market_reader=lambda c, t: current[0],
            mandate=mandate,
            binding=binding,
            constitution=constitution,
            qualified_run_versions=frozenset({binding.run_versions_hash}),
        )(c, t)

    runtime = IsolatedPlanRuntime(db, read_facts=facts)
    result = runtime.submit("ten-contract:" + instrument, intent, now=now)
    if initial.trading_date_resolution.trading_date.value >= rule.delivery_restrictions.new_open_forbidden_from.value:
        assert result["outcome"] == "REJECT" and result["reason"] == "RISK_NOT_APPROVED"
        with db.connect() as c:
            assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
            assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
            assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == 0
        output = os.environ.get("TEN_OWNER_EVIDENCE_DIR")
        if output:
            target = Path(output)
            target.mkdir(parents=True, exist_ok=True)
            (target / (instrument + ".old-rule-rejection.json")).write_text(
                json.dumps(
                    {
                        "instrument": instrument,
                        "mode": "SYNTHETIC_ISOLATED_REVIEWED_RULE_REJECTION",
                        "reviewed_rule_file_sha256": rule_sha,
                        "new_open_forbidden_from": str(rule.delivery_restrictions.new_open_forbidden_from),
                        "outcome": result["outcome"],
                        "reason": result["reason"],
                        "orders": 0,
                        "fills": 0,
                        "ledger_entries": 0,
                        "real_order_routing": False,
                    },
                    indent=2,
                )
                + "\n"
            )
        return
    assert result["outcome"] == "RESOLVED", result["reason"]
    assert result["resolved"]["instrument"] == instrument
    assert Decimal(result["resolved"]["quantity"]) == 1
    assert Decimal(result["resolved"]["protection"]["stop_price"]) == stop
    assert runtime.submit("ten-contract:" + instrument, intent, now=now)["order_id"] == result["order_id"]
    later = _market(at(15), at(16), bid=str(bid), ask=str(ask), same_rule_as=initial)
    current[0] = later
    assert len(runtime.market_event(later, now=later.as_of)) == 1
    assert runtime.market_event(later, now=later.as_of) == ()
    final = _market(at(17), at(18), bid=str(stop - tick), ask=str(stop), same_rule_as=later)
    current[0] = final
    assert len(runtime.market_event(final, now=final.as_of)) == 1
    with db.begin() as c:
        state = sim.state(c)
        assert state.positions == () and state.pending_orders == 0
        assert state.conservation_residual == 0
        expected_pnl = -3 * tick * rule.multiplier.amount

        def fee_at(fee, price):
            return (
                fee.per_lot.amount
                if fee.per_lot is not None
                else price * rule.multiplier.amount * fee.notional_rate.value
            )

        expected_fees = fee_at(rule.fees.open_fee, ask) + fee_at(rule.fees.close_today_fee, stop - tick)
        assert state.realized_pnl == expected_pnl
        assert state.fees == expected_fees
        assert state.cash == state.initial_cash + expected_pnl - expected_fees
        orders = c.execute(text("SELECT instrument,count(*) FROM fao.grok_simulation_order GROUP BY instrument")).all()
        fills = c.execute(text("SELECT instrument,count(*) FROM fao.grok_simulation_fill GROUP BY instrument")).all()
        assert orders == [(instrument, 2)] and fills == [(instrument, 2)]
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.autonomy_gate_receipt WHERE plan_id=:id"), {"id": plan.plan_id.value}
            ).scalar_one()
            == 1
        )
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == 3
    output = os.environ.get("TEN_OWNER_EVIDENCE_DIR")
    if output:
        target = Path(output)
        target.mkdir(parents=True, exist_ok=True)
        (target / (instrument + ".json")).write_text(
            json.dumps(
                {
                    "instrument": instrument,
                    "mode": "SYNTHETIC_ISOLATED_OWNER_ROUTING_ONLY",
                    "reviewed_rule_file_sha256": rule_sha,
                    "rule_sha256": initial.rule_resolution.rule_content_sha256,
                    "tick": str(tick),
                    "multiplier": str(rule.multiplier.amount),
                    "fee_basis": rule.fees.open_fee.basis.value,
                    "orders": 2,
                    "fills": 2,
                    "ledger_entries": 3,
                    "realized_pnl": str(state.realized_pnl),
                    "fees": str(state.fees),
                    "final_cash": str(state.cash),
                    "final_flat": True,
                    "cash_conservation_residual": str(state.conservation_residual),
                    "real_order_routing": False,
                    "model_calls": 0,
                },
                default=str,
                indent=2,
            )
            + "\n"
        )
