"""First daily-limit quote and Q4 cursor commit atomically in disposable PostgreSQL."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from futures_agent_os.portfolio_risk import RiskConstitution

from futures_agent_os.accounting_settlement.persistent_simulation import (
    DailyPriceLimitConflict,
    PersistentSimulation,
)
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import DynamicRuleRelease
from futures_agent_os.reference_market_data import (
    ContractRuleResolver,
    DatasetLayer,
    MarketSnapshot,
    RuleEffectiveInterval,
)
from futures_agent_os.reference_market_data.dynamic_price_limits import (
    DailyPriceLimitFact,
    DailyQuoteLineage,
    DynamicPriceLimitContext,
    DynamicPriceLimitPolicy,
    ReviewedEconomicRule,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt, TradingDate, canonical_json_text, canonical_sha256

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "contract"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from test_market_snapshot_contracts import at  # noqa: E402
from test_grok_002_simulation_postgresql import _market, _proposal  # noqa: E402
from run_grok_simulation_service import validate_recovered_dynamic_authority  # noqa: E402

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL via FAO_DATABASE_URL")


@pytest.fixture
def db():
    assert DATABASE_URL and "fao_grok006_dynamic_test_" in DATABASE_URL
    engine = create_engine(DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(text("DELETE FROM fao.grok_daily_price_limit_conflict"))
        connection.execute(text("DELETE FROM fao.grok_daily_price_limit"))
        for table in (
            "equity_mark",
            "market_mark",
            "ledger",
            "lot",
            "fill",
            "market_event",
            "decision",
            "order",
            "account",
        ):
            connection.execute(text(f"DELETE FROM fao.grok_simulation_{table}"))
    try:
        yield engine
    finally:
        engine.dispose()


def _dynamic_market(minute: int, *, second: int = 0, anchor: DailyPriceLimitFact | None = None, lower="5900.0"):
    timestamp = RecordedAt(at(13, minute).value + timedelta(seconds=second))
    base = _market(timestamp, timestamp)
    old = base.rule_resolution.rule
    economic = ReviewedEconomicRule(
        old.instrument,
        old.version,
        RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-09-01")),
        old.provenance,
        old.multiplier,
        old.tick_size,
        old.minimum_order_quantity,
        old.margin,
        old.fees,
        old.sessions,
        old.last_trading_date,
        old.delivery_restrictions,
        old.limits,
        old.offset_rules,
        "b" * 64,
    )
    policy = DynamicPriceLimitPolicy(
        "test-daily-limit-source",
        1,
        economic.effective,
        old.last_trading_date,
        old.provenance,
        "tqsdk:quote:v1",
        "a" * 64,
    )
    quote = {
        "actual_contract": old.instrument.reference_id,
        "source_time": base.observations[-1].event_time.value.isoformat(),
        "acquired_at": base.as_of.value.isoformat(),
        "lower_limit": lower,
        "upper_limit": "6100.0",
        "price_tick": "1.0",
    }
    raw_json = canonical_json_text(quote)
    fact = anchor or DailyPriceLimitFact.freeze(
        instrument=old.instrument.reference_id,
        trading_date=base.trading_date_resolution.trading_date,
        lower=Decimal(lower),
        upper=Decimal("6100.0"),
        source_time=base.observations[-1].event_time,
        acquired_at=base.as_of,
        source_quote_sha256=canonical_sha256(quote),
        source_ref="tqsdk:quote:v1",
        policy_sha256=policy.content_sha256,
        economic_sha256=economic.content_sha256,
    )
    raw = replace(
        base.dataset_manifest,
        dataset_id=EntityId.new("dataset"),
        layer=DatasetLayer.RAW,
        content_hash=f"sha256:{canonical_sha256(quote)}",
        upstream_manifest_ids=(),
    )
    normalized = replace(
        base.dataset_manifest,
        dataset_id=EntityId.new("dataset"),
        upstream_manifest_ids=(raw.dataset_id,),
    )
    q4 = replace(base.dataset_manifest, upstream_manifest_ids=(normalized.dataset_id,))
    context = DynamicPriceLimitContext(
        policy,
        economic,
        fact,
        DailyQuoteLineage(raw, normalized, raw_json, old.instrument.reference_id),
    )
    registry = context.derived_registry()
    resolved = ContractRuleResolver(registry).resolve(old.instrument, fact.trading_date, base.as_of)
    return MarketSnapshot.freeze(
        base.snapshot_id,
        base.as_of,
        base.trading_date_resolution,
        base.trading_calendar,
        base.observations,
        base.reference_resolutions,
        registry,
        resolved,
        q4,
        base.schema_version,
        base.quality_policy,
        base.intended_purpose,
        context,
    )


def test_first_q4_daily_fact_and_cursor_are_atomic_and_later_quote_reuses_anchor(db):
    owner = PersistentSimulation()
    first = _dynamic_market(0)
    later = _dynamic_market(1, anchor=first.dynamic_price_limit_context.fact)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        assert owner.consume_snapshot(connection, first, first.as_of) == ()
        assert owner.consume_snapshot(connection, later, later.as_of) == ()
        facts = connection.execute(text("SELECT fact_sha256,first_snapshot_id FROM fao.grok_daily_price_limit")).all()
        assert facts == [(first.dynamic_price_limit_context.fact.content_sha256, first.snapshot_id.value)]
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 2
    assert first.rule_resolution.rule.rule_id == later.rule_resolution.rule.rule_id


def test_crash_before_commit_replays_daily_fact_with_the_same_q4_cursor(db):
    owner = PersistentSimulation()
    first = _dynamic_market(0)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
    with pytest.raises(RuntimeError, match="injected crash"):
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            owner.consume_snapshot(connection, first, first.as_of)
            raise RuntimeError("injected crash")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert connection.execute(text("SELECT count(*) FROM fao.grok_daily_price_limit")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 0
        owner.consume_snapshot(connection, first, first.as_of)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_daily_price_limit")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 1


def test_changed_daily_bounds_fail_closed_without_consuming_q4(db):
    owner = PersistentSimulation()
    first = _dynamic_market(0)
    conflicting = _dynamic_market(1, lower="5899.0")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        order = owner.accept_proposal(
            connection,
            request_key="dynamic-conflict-order",
            proposal=_proposal(first),
            snapshot=first,
            constitution=RiskConstitution(
                "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
            ),
            now=first.as_of,
        )
        assert order is not None
    with pytest.raises(DailyPriceLimitConflict) as caught:
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            owner.consume_snapshot(connection, conflicting, conflicting.as_of)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.record_daily_limit_conflict(connection, caught.value, conflicting.as_of)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_daily_price_limit_conflict")).scalar_one() == 1
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE order_id=:id"), {"id": order.order_id.value}
            ).scalar_one()
            == "CANCELLED"
        )


def test_night_restart_checks_active_trading_date_and_rejects_changed_authority(db):
    owner = PersistentSimulation()
    first = _dynamic_market(0)
    context = first.dynamic_price_limit_context
    assert context is not None
    later = _dynamic_market(0, second=1, anchor=context.fact)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        order = owner.accept_proposal(
            connection,
            request_key="dynamic-night-order",
            proposal=_proposal(first),
            snapshot=first,
            constitution=RiskConstitution(
                "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
            ),
            now=first.as_of,
        )
        assert order is not None
        assert len(owner.consume_snapshot(connection, later, later.as_of)) == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 1
    release = DynamicRuleRelease(1, context.policy, (context.economic_rule,), "c" * 64)
    registry = SimpleNamespace(
        resolve=lambda _instrument, _as_of: SimpleNamespace(target=context.economic_rule.instrument)
    )
    # 13:01 UTC is 21:01 Shanghai on 8/24, but the active trading date is 8/25.
    validate_recovered_dynamic_authority(db, release, registry, first.trading_calendar, later.as_of)
    changed_policy = replace(context.policy, content_sha256="d" * 64)
    with pytest.raises(ValueError, match="durable daily-limit authority"):
        validate_recovered_dynamic_authority(
            db, replace(release, policy=changed_policy), registry, first.trading_calendar, later.as_of
        )
    narrowed_economics = replace(
        context.economic_rule,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-08-26")),
    )
    with pytest.raises(ValueError, match="continuous reviewed future authority"):
        validate_recovered_dynamic_authority(
            db, replace(release, rules=(narrowed_economics,)), registry, first.trading_calendar, later.as_of
        )
    weekend_gap = replace(
        context.economic_rule,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-08-29")),
    )
    with pytest.raises(ValueError, match="continuous reviewed future authority"):
        validate_recovered_dynamic_authority(
            db, replace(release, rules=(weekend_gap,)), registry, first.trading_calendar, later.as_of
        )
