"""First daily-limit quote and Q4 cursor commit atomically in disposable PostgreSQL."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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
    CalendarClosure,
    ClosureKind,
    ContractRuleResolver,
    DatasetLayer,
    MarketSnapshot,
    market_snapshot_content_sha256,
    RuleEffectiveInterval,
    SessionPhase,
    SessionPhaseOccurrence,
    TradingCalendar,
    TradingDateService,
    TradingSessionOccurrence,
    trading_calendar_content_sha256,
)
from futures_agent_os.reference_market_data.dynamic_price_limits import (
    DailyPriceLimitFact,
    DailyQuoteLineage,
    DynamicPriceLimitContext,
    DynamicPriceLimitPolicy,
    ReviewedEconomicRule,
    SimulationOpenGrant,
)
from futures_agent_os.shared_kernel import (
    EntityId,
    RecordedAt,
    ShanghaiTimestamp,
    TradingDate,
    canonical_json_text,
    canonical_sha256,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "contract"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from test_market_snapshot_contracts import at  # noqa: E402
from test_grok_002_simulation_postgresql import _market, _next_day_market, _proposal  # noqa: E402
from run_grok_simulation_service import (  # noqa: E402
    record_startup_outages,
    recovery_blocked_scopes,
    validate_recovered_dynamic_authority,
)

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
        connection.execute(text("DELETE FROM fao.grok_operator_control"))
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


def _dynamic_market(
    minute: int,
    *,
    second: int = 0,
    anchor: DailyPriceLimitFact | None = None,
    lower="5900.0",
    economic_until="2026-09-01",
    policy_until: str | None = None,
    next_economic: bool = False,
    next_calendar: bool = False,
    next_policy: bool = False,
    reviewed_gap: bool = True,
    economic_open_allowed: bool = True,
    open_grant: SimulationOpenGrant | None = None,
):
    timestamp = RecordedAt(at(13, minute).value + timedelta(seconds=second))
    base = _market(timestamp, timestamp, reviewed_gap=reviewed_gap)
    old = base.rule_resolution.rule
    economic = ReviewedEconomicRule(
        old.instrument,
        old.version,
        RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse(economic_until)),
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
        replace(old.offset_rules, open_allowed=economic_open_allowed),
        "b" * 64,
    )
    policy = DynamicPriceLimitPolicy(
        "test-daily-limit-source",
        1,
        RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-08-27"))
        if policy_until
        else economic.effective,
        TradingDate.parse(policy_until) if policy_until else old.last_trading_date,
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
    following = (
        (
            replace(
                economic,
                version=economic.version + 1,
                effective=RuleEffectiveInterval(TradingDate.parse(economic_until), TradingDate.parse("2026-08-27")),
                content_sha256="c" * 64,
            ),
        )
        if next_economic
        else ()
    )
    context = DynamicPriceLimitContext(
        policy,
        economic,
        fact,
        DailyQuoteLineage(raw, normalized, raw_json, old.instrument.reference_id),
        following,
        (
            replace(
                policy,
                version=policy.version + 1,
                effective=RuleEffectiveInterval(TradingDate.parse("2026-08-26"), TradingDate.parse("2026-08-27")),
                protection_until=TradingDate.parse("2026-08-26"),
                content_sha256="d" * 64,
            ),
        )
        if next_policy
        else (),
        open_grant,
    )
    registry = context.derived_registry()
    resolved = ContractRuleResolver(registry).resolve(old.instrument, fact.trading_date, base.as_of)
    calendar = _next_day_market(base).trading_calendar if next_calendar else base.trading_calendar
    date_resolution = (
        TradingDateService(calendar).resolve(
            old.instrument.variety, base.trading_date_resolution.market_time, base.as_of
        )
        if next_calendar
        else base.trading_date_resolution
    )
    return MarketSnapshot.freeze(
        base.snapshot_id,
        base.as_of,
        date_resolution,
        calendar,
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


def _one_lot_open_grant(first: MarketSnapshot) -> SimulationOpenGrant:
    context = first.dynamic_price_limit_context
    assert context is not None
    return SimulationOpenGrant(
        "test-one-lot-open",
        1,
        "operator-simulation:test-one-lot",
        context.fact.instrument,
        RecordedAt(first.as_of.value + timedelta(seconds=30)),
        Decimal(1),
        Decimal(1),
        "e" * 64,
    )


def test_immutable_daily_anchor_accepts_later_simulation_open_grant_and_recovers_lot(db):
    owner = PersistentSimulation()
    options = dict(
        economic_until="2026-08-26",
        policy_until="2026-08-25",
        next_economic=True,
        next_calendar=True,
        next_policy=True,
        economic_open_allowed=False,
    )
    first = _dynamic_market(0, **options)
    context = first.dynamic_price_limit_context
    assert context is not None
    grant = _one_lot_open_grant(first)
    granted = _dynamic_market(1, anchor=context.fact, open_grant=grant, **options)
    filled = _dynamic_market(1, second=1, anchor=context.fact, open_grant=grant, **options)
    assert first.rule_resolution.rule.rule_id != granted.rule_resolution.rule.rule_id
    assert not first.rule_resolution.rule.offset_rules.open_allowed
    assert granted.rule_resolution.rule.offset_rules.open_allowed
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        anchor_before = connection.execute(
            text("""SELECT fact_sha256,policy_sha256,economic_sha256,
            derived_rule_id,derived_rule_sha256 FROM fao.grok_daily_price_limit""")
        ).one()
        owner.consume_snapshot(connection, granted, granted.as_of)
        assert (
            connection.execute(
                text("""SELECT fact_sha256,policy_sha256,economic_sha256,
            derived_rule_id,derived_rule_sha256 FROM fao.grok_daily_price_limit""")
            ).one()
            == anchor_before
        )
        order = owner.accept_proposal(
            connection,
            request_key="later-one-lot-grant",
            proposal=_proposal(granted),
            snapshot=granted,
            constitution=constitution,
            now=granted.as_of,
        )
        assert order is not None
        assert len(owner.consume_snapshot(connection, filled, filled.as_of)) == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 1
    approved = granted.dynamic_price_limit_context
    assert approved is not None
    release = DynamicRuleRelease(
        2,
        approved.policy,
        (approved.economic_rule, *approved.future_economic_rules),
        "f" * 64,
        future_policies=approved.future_policies,
        simulation_open_grants=(grant,),
    )
    registry = SimpleNamespace(
        resolve=lambda _instrument, _as_of: SimpleNamespace(target=approved.economic_rule.instrument)
    )
    validate_recovered_dynamic_authority(
        db, release, registry, granted.trading_calendar, RecordedAt(first.as_of.value + timedelta(minutes=3))
    )
    with pytest.raises(ValueError, match="simulation OPEN grant"):
        validate_recovered_dynamic_authority(
            db, replace(release, simulation_open_grants=()), registry, granted.trading_calendar, filled.as_of
        )
    close_only = _dynamic_market(3, anchor=context.fact, open_grant=grant, **options)
    assert close_only.rule_resolution.rule.offset_rules.open_allowed
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("""INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id)
                VALUES (TRUE,TRUE,:now,'pause-after-fill')"""),
            {"now": close_only.as_of.value},
        )
        assert len(owner.consume_snapshot(connection, close_only, close_only.as_of)) == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2
        assert (
            connection.execute(
                text("""SELECT fact_sha256,policy_sha256,economic_sha256,
                derived_rule_id,derived_rule_sha256 FROM fao.grok_daily_price_limit""")
            ).one()
            == anchor_before
        )


def test_pause_rejects_direct_owner_open_and_cancels_unfilled_entry_while_grant_persists(db):
    owner = PersistentSimulation()
    options = dict(
        economic_until="2026-08-26",
        policy_until="2026-08-25",
        next_economic=True,
        next_calendar=True,
        next_policy=True,
        economic_open_allowed=False,
    )
    first = _dynamic_market(0, **options)
    context = first.dynamic_price_limit_context
    assert context is not None
    grant = _one_lot_open_grant(first)
    granted = _dynamic_market(1, anchor=context.fact, open_grant=grant, **options)
    after_pause = _dynamic_market(1, second=1, anchor=context.fact, open_grant=grant, **options)
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        owner.consume_snapshot(connection, granted, granted.as_of)
        connection.execute(
            text("""INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id)
                VALUES (TRUE,TRUE,:now,'pause-before-open')"""),
            {"now": granted.as_of.value},
        )
        with pytest.raises(ValueError, match="pause blocks new opening"):
            owner.accept_proposal(
                connection,
                request_key="paused-direct-owner-open",
                proposal=_proposal(granted),
                snapshot=granted,
                constitution=constitution,
                now=granted.as_of,
            )
        connection.execute(text("UPDATE fao.grok_operator_control SET paused=FALSE,request_id='resume-one-lot'"))
        order = owner.accept_proposal(
            connection,
            request_key="resumed-one-lot",
            proposal=_proposal(granted),
            snapshot=granted,
            constitution=constitution,
            now=granted.as_of,
        )
        assert order is not None
    approved = granted.dynamic_price_limit_context
    assert approved is not None
    release = DynamicRuleRelease(
        2,
        approved.policy,
        (approved.economic_rule, *approved.future_economic_rules),
        "f" * 64,
        future_policies=approved.future_policies,
        simulation_open_grants=(grant,),
    )
    registry = SimpleNamespace(
        resolve=lambda _instrument, _as_of: SimpleNamespace(target=approved.economic_rule.instrument)
    )
    validate_recovered_dynamic_authority(db, release, registry, granted.trading_calendar, granted.as_of)
    with pytest.raises(ValueError, match="simulation OPEN grant"):
        validate_recovered_dynamic_authority(
            db, replace(release, simulation_open_grants=()), registry, granted.trading_calendar, granted.as_of
        )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(text("UPDATE fao.grok_operator_control SET paused=TRUE,request_id='pause-pending'"))
        order_count = connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one()
        replayed = owner.accept_proposal(
            connection,
            request_key="resumed-one-lot",
            proposal=_proposal(granted),
            snapshot=granted,
            constitution=constitution,
            now=after_pause.as_of,
        )
        assert replayed == order
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == order_count
        with pytest.raises(ValueError, match="request key reused with different proposal content"):
            owner.accept_proposal(
                connection,
                request_key="resumed-one-lot",
                proposal=_proposal(after_pause),
                snapshot=after_pause,
                constitution=constitution,
                now=after_pause.as_of,
            )
        with pytest.raises(ValueError, match="pause blocks new opening"):
            owner.accept_proposal(
                connection,
                request_key="new-one-lot-during-pause",
                proposal=_proposal(granted),
                snapshot=granted,
                constitution=constitution,
                now=after_pause.as_of,
            )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == order_count
        assert owner.consume_snapshot(connection, after_pause, after_pause.as_of) == ()
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE order_id=:id"), {"id": order.order_id.value}
            ).scalar_one()
            == "CANCELLED"
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
        connection.execute(text("UPDATE fao.grok_operator_control SET paused=FALSE,request_id='resume-pending'"))
        later = _dynamic_market(2, anchor=context.fact, open_grant=grant, **options)
        owner.consume_snapshot(connection, later, later.as_of)
        assert (
            owner.accept_proposal(
                connection,
                request_key="persistent-grant-after-resume",
                proposal=_proposal(later),
                snapshot=later,
                constitution=constitution,
                now=later.as_of,
            )
            is not None
        )


def test_short_reviewed_release_opens_only_with_next_session_close_authority(db):
    owner = PersistentSimulation()
    first = _dynamic_market(0, economic_until="2026-08-26", policy_until="2026-08-26", next_calendar=True)
    approved = _dynamic_market(
        0,
        anchor=first.dynamic_price_limit_context.fact,
        economic_until="2026-08-26",
        policy_until="2026-08-26",
        next_economic=True,
        next_calendar=True,
    )
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        with pytest.raises(ValueError, match="next-session economics"):
            owner.accept_proposal(
                connection,
                request_key="no-reviewed-next-economics",
                proposal=_proposal(first),
                snapshot=first,
                constitution=constitution,
                now=first.as_of,
            )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 0
        assert owner.state(connection).cash == Decimal("1000000")
        assert (
            owner.accept_proposal(
                connection,
                request_key="reviewed-next-close",
                proposal=_proposal(approved),
                snapshot=approved,
                constitution=constitution,
                now=approved.as_of,
            )
            is not None
        )


def test_distinct_prepublished_next_policy_preserves_today_anchor_and_allows_open(db):
    owner = PersistentSimulation()
    current = _dynamic_market(
        0,
        economic_until="2026-08-26",
        policy_until="2026-08-25",
        next_economic=True,
        next_calendar=True,
    )
    today = current.dynamic_price_limit_context
    assert today is not None
    reviewed = _dynamic_market(
        0,
        anchor=today.fact,
        economic_until="2026-08-26",
        policy_until="2026-08-25",
        next_economic=True,
        next_calendar=True,
        next_policy=True,
    )
    approved = reviewed.dynamic_price_limit_context
    assert approved is not None
    next_day = TradingDate.parse("2026-08-26")
    assert approved.derived_rule().rule_id == today.derived_rule().rule_id
    assert approved.fact.policy_sha256 == today.policy.content_sha256
    assert approved.reviewed_policy_for(next_day, reviewed.as_of) == approved.future_policies[0]

    def digest(context):
        return market_snapshot_content_sha256(
            current.as_of,
            current.trading_date_resolution,
            current.trading_calendar,
            current.observations,
            current.reference_resolutions,
            current.contract_rule_registry,
            current.rule_resolution,
            current.dataset_manifest,
            current.schema_version,
            current.quality_policy,
            current.intended_purpose,
            context,
        )

    assert digest(today) != digest(approved)
    assert digest(approved) != digest(
        replace(approved, future_policies=(replace(approved.future_policies[0], content_sha256="e" * 64),))
    )
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), current.as_of)
        owner.consume_snapshot(connection, current, current.as_of)
        with pytest.raises(ValueError, match="next-session close and limit-source coverage"):
            owner.accept_proposal(
                connection,
                request_key="missing-next-policy",
                proposal=_proposal(current),
                snapshot=current,
                constitution=constitution,
                now=current.as_of,
            )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 0
        assert (
            owner.accept_proposal(
                connection,
                request_key="prepublished-next-policy",
                proposal=_proposal(reviewed),
                snapshot=reviewed,
                constitution=constitution,
                now=reviewed.as_of,
            )
            is not None
        )


def test_empty_account_restart_requires_retained_q4_policy_history(db):
    owner = PersistentSimulation()
    first = _dynamic_market(
        0,
        economic_until="2026-08-26",
        policy_until="2026-08-25",
        next_economic=True,
        next_calendar=True,
        next_policy=True,
    )
    context = first.dynamic_price_limit_context
    assert context is not None
    contract = context.economic_rule.instrument.reference_id
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    registry = SimpleNamespace(
        resolve=lambda _instrument, _as_of: SimpleNamespace(target=context.economic_rule.instrument)
    )
    rolled = DynamicRuleRelease(
        2,
        context.future_policies[0],
        (context.economic_rule, *context.future_economic_rules),
        "f" * 64,
        (context.policy,),
    )
    missing = replace(rolled, historical_policies=())
    with pytest.raises(ValueError, match="durable daily-limit authority"):
        validate_recovered_dynamic_authority(
            db, missing, registry, first.trading_calendar, first.as_of, frozenset((contract,))
        )
    assert recovery_blocked_scopes(
        db, missing, registry, first.trading_calendar, first.as_of, (), (contract,)
    ) == frozenset(("SHFE.AG",))
    validate_recovered_dynamic_authority(
        db, rolled, registry, first.trading_calendar, first.as_of, frozenset((contract,))
    )
    assert not recovery_blocked_scopes(db, rolled, registry, first.trading_calendar, first.as_of, (), (contract,))


def test_weekday_gap_requires_visible_holiday_closures_for_open_and_recovery(db):
    owner = PersistentSimulation()
    missing = _dynamic_market(0, reviewed_gap=False)
    context = missing.dynamic_price_limit_context
    assert context is not None
    calendar = missing.trading_calendar
    exchange = context.economic_rule.instrument.variety.exchange
    provenance = missing.trading_date_resolution.schedule.provenance
    closures = calendar.closures + tuple(
        CalendarClosure(
            exchange,
            TradingDate.parse(day).value,
            ClosureKind.HOLIDAY,
            ShanghaiTimestamp.from_iso("2026-08-24T10:00:00+08:00"),
            1,
            provenance,
            EntityId.new("trading_calendar_revision"),
        )
        for day in ("2026-08-26", "2026-08-27")
    )
    reviewed_calendar = TradingCalendar(
        EntityId.new("trading_calendar"),
        calendar.release_version + 1,
        calendar.schedules,
        closures,
        calendar.reference_events,
        trading_calendar_content_sha256(calendar.schedules, closures, calendar.reference_events),
    )
    reviewed_date = TradingDateService(reviewed_calendar).resolve(
        context.economic_rule.instrument.variety, missing.trading_date_resolution.market_time, missing.as_of
    )
    reviewed = MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        missing.as_of,
        reviewed_date,
        reviewed_calendar,
        missing.observations,
        missing.reference_resolutions,
        missing.contract_rule_registry,
        missing.rule_resolution,
        missing.dataset_manifest,
        missing.schema_version,
        missing.quality_policy,
        missing.intended_purpose,
        context,
    )
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), missing.as_of)
        owner.consume_snapshot(connection, missing, missing.as_of)
        with pytest.raises(ValueError, match="unproven calendar gap"):
            owner.accept_proposal(
                connection,
                request_key="unknown-weekday-gap",
                proposal=_proposal(missing),
                snapshot=missing,
                constitution=constitution,
                now=missing.as_of,
            )
        assert (
            owner.accept_proposal(
                connection,
                request_key="explicit-holiday-closure",
                proposal=_proposal(reviewed),
                snapshot=reviewed,
                constitution=constitution,
                now=reviewed.as_of,
            )
            is not None
        )
        later = _dynamic_market(0, second=1, anchor=context.fact, reviewed_gap=False)
        assert len(owner.consume_snapshot(connection, later, later.as_of)) == 1
    release = DynamicRuleRelease(1, context.policy, (context.economic_rule,), "c" * 64)
    registry = SimpleNamespace(
        resolve=lambda _instrument, _as_of: SimpleNamespace(target=context.economic_rule.instrument)
    )
    with pytest.raises(ValueError, match="unproven calendar gap"):
        validate_recovered_dynamic_authority(db, release, registry, calendar, later.as_of)
    validate_recovered_dynamic_authority(db, release, registry, reviewed_calendar, later.as_of)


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
    first = _dynamic_market(0, next_calendar=True)
    conflicting = _dynamic_market(1, lower="5899.0", next_calendar=True)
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
    first = _dynamic_market(0, next_calendar=True)
    context = first.dynamic_price_limit_context
    assert context is not None
    later = _dynamic_market(0, second=1, anchor=context.fact, next_calendar=True)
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
    with pytest.raises(ValueError, match="reviewed active and next-session authority"):
        validate_recovered_dynamic_authority(
            db, replace(release, rules=(narrowed_economics,)), registry, first.trading_calendar, later.as_of
        )
    weekend_gap = replace(
        context.economic_rule,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-08-29")),
    )
    validate_recovered_dynamic_authority(
        db, replace(release, rules=(weekend_gap,)), registry, first.trading_calendar, later.as_of
    )


def test_missing_renewal_preserves_open_lot_stop_and_records_outage(db):
    owner = PersistentSimulation()
    first = _dynamic_market(
        0, economic_until="2026-08-26", policy_until="2026-08-26", next_economic=True, next_calendar=True
    )
    context = first.dynamic_price_limit_context
    assert context is not None
    later = _dynamic_market(
        0,
        second=1,
        anchor=context.fact,
        economic_until="2026-08-26",
        policy_until="2026-08-26",
        next_economic=True,
        next_calendar=True,
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        owner.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        owner.consume_snapshot(connection, first, first.as_of)
        order = owner.accept_proposal(
            connection,
            request_key="rolling-protected-order",
            proposal=_proposal(first),
            snapshot=first,
            constitution=RiskConstitution(
                "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
            ),
            now=first.as_of,
        )
        assert order is not None
        assert len(owner.consume_snapshot(connection, later, later.as_of)) == 1
        durable_before = connection.execute(
            text("SELECT lot_id,stop_price,quantity FROM fao.grok_simulation_lot")
        ).one()
        fills_before = connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one()
        fact_before = connection.execute(
            text("SELECT fact_sha256,policy_sha256,economic_sha256 FROM fao.grok_daily_price_limit")
        ).one()
    release = DynamicRuleRelease(1, context.policy, (context.economic_rule, *context.future_economic_rules), "c" * 64)
    registry = SimpleNamespace(
        resolve=lambda _instrument, _as_of: SimpleNamespace(target=context.economic_rule.instrument)
    )
    validate_recovered_dynamic_authority(db, release, registry, first.trading_calendar, later.as_of)
    with pytest.raises(ValueError, match="active and next-session authority"):
        validate_recovered_dynamic_authority(
            db, replace(release, rules=(context.economic_rule,)), registry, first.trading_calendar, later.as_of
        )
    record_startup_outages(db, (context.economic_rule.instrument.reference_id,), later.as_of)
    with db.connect() as connection:
        assert (
            connection.execute(text("SELECT lot_id,stop_price,quantity FROM fao.grok_simulation_lot")).one()
            == durable_before
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == fills_before
        assert (
            connection.execute(
                text("SELECT fact_sha256,policy_sha256,economic_sha256 FROM fao.grok_daily_price_limit")
            ).one()
            == fact_before
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_outage WHERE ended_at IS NULL AND symbol=:symbol"),
                {"symbol": context.economic_rule.instrument.reference_id},
            ).scalar_one()
            == 1
        )

    # After the short authority expires, recovery uses newly reviewed dates.
    # The original first-quote hashes remain in the release as history.
    schedules = list(first.trading_calendar.schedules)
    template = schedules[-1]
    for day in ("2026-08-27",):
        phase = SessionPhaseOccurrence(
            SessionPhase.CONTINUOUS,
            ShanghaiTimestamp.from_iso(f"{day}T13:30:00+08:00"),
            ShanghaiTimestamp.from_iso(f"{day}T15:00:00+08:00"),
        )
        schedules.append(
            replace(
                template,
                trading_date=TradingDate.parse(day),
                sessions=(TradingSessionOccurrence("DAY", (phase,)),),
                revision_id=EntityId.new("trading_calendar_revision"),
            )
        )
    closures = tuple(
        closure
        for closure in first.trading_calendar.closures
        if not (
            closure.exchange == context.economic_rule.instrument.variety.exchange
            and closure.calendar_date == TradingDate.parse("2026-08-27").value
        )
    )
    calendar = TradingCalendar(
        EntityId.new("trading_calendar"),
        first.trading_calendar.release_version + 1,
        tuple(schedules),
        closures,
        first.trading_calendar.reference_events,
        trading_calendar_content_sha256(tuple(schedules), closures, first.trading_calendar.reference_events),
    )
    renewed_policy = replace(
        context.policy,
        version=context.policy.version + 1,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-27"), TradingDate.parse("2026-08-29")),
        protection_until=TradingDate.parse("2026-08-28"),
        content_sha256="d" * 64,
    )
    renewed_economic = replace(
        context.future_economic_rules[0],
        version=context.future_economic_rules[0].version + 1,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-27"), TradingDate.parse("2026-08-29")),
        content_sha256="e" * 64,
    )
    renewed = DynamicRuleRelease(
        2,
        renewed_policy,
        (*release.rules, renewed_economic),
        "f" * 64,
        (context.policy,),
    )
    future_now = RecordedAt(datetime(2026, 8, 27, 6, 0, 2, tzinfo=UTC))
    validate_recovered_dynamic_authority(db, renewed, registry, calendar, future_now)
    with pytest.raises(ValueError, match="durable daily-limit authority"):
        validate_recovered_dynamic_authority(
            db, replace(renewed, historical_policies=()), registry, calendar, future_now
        )
