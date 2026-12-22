"""Complete synthetic path from a rule through both review stages and the ledger.

All quotes, calendars, synthetic contract economics, research passes and provider
verdicts in this file are fixtures. No owner-side review receipts are fabricated
after the full phase. No live instance or provider can be reached.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import os

import pytest
from sqlalchemy import text

from arch004_market_fixture import _market
from test_grok_002_simulation_postgresql import db as simulation_db  # noqa: F401
from test_arch_004_plan_owner_postgresql import _authorities
from test_bar_review_postgresql import prepared

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.arch_plan_runtime import CanonicalExecutionFactsReader, IsolatedPlanRuntime
from futures_agent_os.adapters.quote_review_path import QuoteReviewPath
from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument
from futures_agent_os.agent_orchestration import bar_review as qr
from futures_agent_os.agent_orchestration.universe_authority import INSTRUMENTS
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.reference_market_data.market_snapshots import _observation_content_sha256
from futures_agent_os.reference_market_data.proposal_reference import simulation_rule_inputs
from futures_agent_os.shared_kernel import RecordedAt

pytestmark = pytest.mark.skipif(
    "fao_arch007_shadow_" not in os.getenv("FAO_DATABASE_URL", ""), reason="requires disposable ARCH-007 PostgreSQL"
)


@pytest.fixture
def account_db(request):
    db = request.getfixturevalue("simulation_db")
    with db.begin() as c:
        c.execute(
            text("""INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id)
            VALUES(TRUE,false,CURRENT_TIMESTAMP,'isolated-quote-chain') ON CONFLICT(singleton)
            DO UPDATE SET paused=false,stop_token=NULL""")
        )
    try:
        yield db
    finally:
        with db.begin() as c:
            c.execute(text("DELETE FROM fao.arch_trade_intent"))
            c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
            c.execute(text("DELETE FROM fao.arch_risk_reduction"))


@pytest.mark.parametrize("index, instrument", list(enumerate(INSTRUMENTS)))
def test_same_subject_through_real_owner_validation_and_protected_exit(
    account_db, tmp_path, monkeypatch, index, instrument
):
    db = account_db
    short = bool(index % 2)
    source = []

    def bind(expert, s, now):
        # Translate the whole synthetic setup onto the fixture rule's price
        # lattice. Bind the terminal Q4 and fee schedule before any review.
        at = RecordedAt.from_datetime(now)
        rules = replace(_market(at, at).rule_resolution.rule, instrument=parse_instrument(instrument))
        rows = s["research_quote_window"]["records"]
        shift = Decimal(5999) - Decimal(rows[-1]["bid_price"])
        for row in rows:
            for k in ("bid_price", "ask_price"):
                row[k] = str(Decimal(row[k]) + shift)
        latest = rows[-1]
        anchor = _market(
            at,
            at,
            bid=latest["bid_price"],
            ask=latest["ask_price"],
            bid_size=latest["bid_size"],
            ask_size=latest["ask_size"],
            instrument_rule=rules,
        )
        source.append(anchor)
        s["trading_day"] = s["trading_date"] = str(anchor.trading_date_resolution.trading_date)
        s["research_quote_window"]["trading_date"] = s["trading_date"]
        s["session"] = s["session_id"] = s["research_quote_window"]["session"] = "DAY"
        latest.update(
            snapshot_id=str(anchor.snapshot_id),
            snapshot_sha256=anchor.expected_content_sha256,
            observation_sha256=_observation_content_sha256(anchor.active_observations[-1]),
        )
        s["quote_records"] = [dict(latest)]
        from test_bar_review import attach_bars, BREAKOUT, PULLBACK

        attach_bars(s, now, BREAKOUT if short else PULLBACK, short, shift)
        governed = simulation_rule_inputs(anchor)
        s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"] = governed
        expert.execution_policy[qr.KEY]["instruments"][instrument]["parameters"] = governed["parameters"]

    engine, full, transport, args = prepared(tmp_path, monkeypatch, instrument, short, prepare_source=bind)
    try:
        approved = full.run(**args)
        assert approved["decision"] == "FULL_PLAN", approved.get("reason")
        intent = FullTradeIntent.hydrate(approved["intent"])
        assert len(transport.calls) == 4 and "strategy_plan" not in transport.calls
        assert intent.plan.quantity == 1
        anchor = source[0]
        assert intent.plan.protection.source_ref == "q4:" + anchor.expected_content_sha256
        account = args["account_id"]
        sim = PersistentSimulation()
        with db.begin() as c:
            sim.initialize(c, account, anchor.as_of)
            sim.consume_snapshot(c, anchor, anchor.as_of)
        _, mandate, binding, constitution, *_ = _authorities(db, anchor, account, strategy_ref=args["strategy_ref"])
        wall = datetime.now(UTC)
        book = _market(
            RecordedAt.from_datetime(anchor.as_of.value + (wall - anchor.as_of.value) / 2),
            RecordedAt.from_datetime(wall),
            bid="5999",
            ask="6000",
            same_rule_as=anchor,
        )
        watchers = QuoteReviewPath()
        watchers.start(instrument, anchor.as_of.value, anchor, [book])

        def facts(c, t):
            return CanonicalExecutionFactsReader(
                market_reader=lambda c, t: book,
                mandate=mandate,
                binding=binding,
                constitution=constitution,
                qualified_run_versions=frozenset({binding.run_versions_hash}),
            )(c, t)

        runtime = IsolatedPlanRuntime(db, read_facts=facts)
        runtime.quote_path = watchers
        accepted = runtime.submit("quote-chain", intent, now=book.as_of)
        assert accepted["outcome"] == "RESOLVED", accepted["reason"]
        assert accepted["order_id"] is not None
        assert accepted["execution_facts"]["screened_quote_entry"] is True

        def after(seconds):
            return RecordedAt.from_datetime(wall + timedelta(seconds=seconds))

        opening = _market(after(1), after(2), bid="5999", ask="6000", same_rule_as=anchor)
        assert len(runtime.market_event(opening, now=opening.as_of)) == 1
        assert not runtime.market_event(opening, now=opening.as_of)
        protection = intent.plan.protection
        exit_price = protection.stop_price if index % 4 in (2, 3) else protection.take_profit_price
        bid = exit_price - 1 if short else exit_price
        closing = _market(after(3), after(4), bid=str(bid), ask=str(bid + 1), same_rule_as=anchor)
        assert len(runtime.market_event(closing, now=closing.as_of)) == 1
        restarted = IsolatedPlanRuntime(db, read_facts=facts)
        assert restarted.submit("quote-chain", intent, now=closing.as_of)["order_id"] == accepted["order_id"]
        with db.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM fao.grok_simulation_fill")) == 2
            assert c.scalar(text("SELECT count(*) FROM fao.grok_simulation_order")) == 2
            assert not sim.state(c).positions and sim.state(c).conservation_residual == 0
    finally:
        engine.dispose()
