"""Fixed account, post-acceptance Q4 quote and atomic recovery on isolated PostgreSQL."""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.accounting_settlement.persistent_simulation import (
    ContinuousSimulationConfig,
    PersistentSimulation,
)
from futures_agent_os.adapters.tqsdk_owner_gate import owner_materialize_trade_plan
from futures_agent_os.adapters.tqsdk_strategy_agent import TqQuoteStrategyAgent, snapshot_artifact_ref
from futures_agent_os.agent_orchestration import (
    AgentRoleId,
    AgentTaskEnvelope,
    ArtifactKind,
    CATALOG_VERSION,
    TriggerSource,
    definition_for,
)
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.reference_market_data import (
    CalendarClosure,
    ClosureKind,
    ContractFee,
    ContractRuleRegistry,
    ContractRuleResolver,
    DeliveryRestrictions,
    FeeBasis,
    MarketSnapshot,
    OffsetRules,
    ReferenceProvenance,
    RuleEffectiveInterval,
    SessionPhase,
    SessionPhaseOccurrence,
    TradingSessionOccurrence,
    TradingDaySchedule,
    TradingCalendar,
    TradingDateService,
    trading_calendar_content_sha256,
    contract_rule_registry_content_sha256,
)
from futures_agent_os.shared_kernel import (
    EntityId,
    Money,
    Quantity,
    RecordedAt,
    ShanghaiTimestamp,
    TraceContext,
    TradingDate,
)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "contract"))
from test_market_snapshot_contracts import (  # noqa: E402
    at,
    calendar_resolution,
    manifest,
    policy,
    provenance,
    quote,
    resolution,
    snapshot,
)

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL via FAO_DATABASE_URL")


def _proposal(market):
    ref = snapshot_artifact_ref(market)
    correlation = EntityId.new("correlation")
    task = AgentTaskEnvelope(
        EntityId.new("agent_task"),
        EntityId.new("session"),
        correlation,
        TraceContext(correlation, EntityId.new("trace")),
        AgentRoleId.STRATEGY.value,
        CATALOG_VERSION,
        "assess certified quote",
        "produce bounded candidate",
        (TriggerSource.MARKET,),
        (ref,),
        (),
        ("market_snapshot",),
        definition_for(AgentRoleId.STRATEGY.value).budget,
        (ArtifactKind.STRATEGY_CANDIDATE,),
        market.as_of,
        RecordedAt.from_datetime(market.as_of.value + timedelta(minutes=1)),
    )
    return TqQuoteStrategyAgent().propose(task, market)


def _market(
    event,
    available,
    *,
    bid="5999.0",
    ask="6001.0",
    bid_size="2",
    ask_size="1",
    same_rule_as=None,
    close_today_fee=None,
    reviewed_gap=True,
):
    observation = replace(
        quote(event=event, available=available, ingested=available),
        bid_price=replace(quote().bid_price, amount=Decimal(bid)),
        ask_price=replace(quote().ask_price, amount=Decimal(ask)),
        bid_size=Quantity(bid_size, "lot", 1 if Decimal(bid_size) % 1 else 0),
        ask_size=Quantity(ask_size, "lot", 1 if Decimal(ask_size) % 1 else 0),
    )
    market = snapshot(observations=(observation,), as_of=available, calendar=calendar_resolution(available))
    if reviewed_gap:
        # This synthetic calendar jumps from Aug 25 to Aug 28. Prove both
        # intervening weekdays closed rather than treating sparse fixtures as holidays.
        base = market.trading_calendar
        gap_closures = tuple(
            CalendarClosure(
                market.rule_resolution.rule.instrument.variety.exchange,
                date(2026, 8, day),
                ClosureKind.HOLIDAY,
                ShanghaiTimestamp.from_iso("2026-08-24T10:00:00+08:00"),
                1,
                provenance(),
                EntityId.new("trading_calendar_revision"),
            )
            for day in (26, 27)
        )
        closures = base.closures + gap_closures
        calendar = TradingCalendar(
            EntityId.new("trading_calendar"),
            base.release_version + 1,
            base.schedules,
            closures,
            base.reference_events,
            trading_calendar_content_sha256(base.schedules, closures, base.reference_events),
        )
        resolved = TradingDateService(calendar).resolve(
            market.rule_resolution.rule.instrument.variety, market.trading_date_resolution.market_time, available
        )
        market = MarketSnapshot.freeze(
            market.snapshot_id,
            available,
            resolved,
            calendar,
            market.observations,
            market.reference_resolutions,
            market.contract_rule_registry,
            market.rule_resolution,
            market.dataset_manifest,
            market.schema_version,
            market.quality_policy,
            market.intended_purpose,
        )
    if same_rule_as is None:
        return market
    registry = same_rule_as.contract_rule_registry
    if close_today_fee is not None:
        old_rule = same_rule_as.rule_resolution.rule
        updated = replace(
            old_rule,
            rule_id=EntityId.new("contract_rule"),
            version=2,
            fees=replace(
                old_rule.fees, close_today_fee=ContractFee(FeeBasis.PER_LOT, Money(close_today_fee, "CNY", 2))
            ),
        )
        registry = ContractRuleRegistry(
            EntityId.new("contract_rule_registry"), 1, (updated,), contract_rule_registry_content_sha256((updated,))
        )
    result = ContractRuleResolver(registry).resolve(
        same_rule_as.rule_resolution.rule.instrument,
        market.trading_date_resolution.trading_date,
        available,
    )
    return MarketSnapshot.freeze(
        market.snapshot_id,
        available,
        market.trading_date_resolution,
        market.trading_calendar,
        market.observations,
        market.reference_resolutions,
        registry,
        result,
        market.dataset_manifest,
        market.schema_version,
        market.quality_policy,
        market.intended_purpose,
    )


def _next_day_market(prior, target_date="2026-08-26", bid="5998.0", ask="6000.0", unreviewed_gap=False):
    base = prior.trading_calendar
    existing = prior.trading_date_resolution.schedule
    phase = SessionPhaseOccurrence(
        SessionPhase.CONTINUOUS,
        ShanghaiTimestamp.from_iso(f"{target_date}T13:30:00+08:00"),
        ShanghaiTimestamp.from_iso(f"{target_date}T15:00:00+08:00"),
    )
    next_schedule = TradingDaySchedule(
        existing.exchange,
        existing.variety,
        TradingDate.parse(target_date),
        (TradingSessionOccurrence("DAY", (phase,)),),
        existing.event_time,
        1,
        provenance(),
        EntityId.new("trading_calendar_revision"),
    )
    schedules = base.schedules + (next_schedule,)
    closures = tuple(
        closure
        for closure in base.closures
        if not (
            closure.exchange == existing.exchange
            and (
                closure.calendar_date == TradingDate.parse(target_date).value
                or (
                    unreviewed_gap
                    and existing.trading_date.value < closure.calendar_date < TradingDate.parse(target_date).value
                )
            )
        )
    )
    calendar = TradingCalendar(
        EntityId.new("trading_calendar"),
        2,
        schedules,
        closures,
        base.reference_events,
        trading_calendar_content_sha256(schedules, closures, base.reference_events),
    )
    event = RecordedAt(datetime.fromisoformat(f"{target_date}T06:00:01+00:00"))
    available = RecordedAt(datetime.fromisoformat(f"{target_date}T06:00:02+00:00"))
    resolved = TradingDateService(calendar).resolve(
        existing.variety, ShanghaiTimestamp.from_iso(f"{target_date}T14:00:01+08:00"), available
    )
    observation = replace(
        quote(event=event, available=available, ingested=available),
        bid_price=replace(quote().bid_price, amount=Decimal(bid)),
        ask_price=replace(quote().ask_price, amount=Decimal(ask)),
        bid_size=Quantity("2", "lot", 0),
    )
    registry = prior.contract_rule_registry
    rule = ContractRuleResolver(registry).resolve(
        prior.rule_resolution.rule.instrument, TradingDate.parse(target_date), available
    )
    return MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        available,
        resolved,
        calendar,
        (observation,),
        (resolution(observation.reference),),
        registry,
        rule,
        manifest((observation,), available),
        prior.schema_version,
        policy(),
        prior.intended_purpose,
    )


def _other_contract_market(market, same_rule_as=None):
    original = market.active_observations[-1]
    target = (
        same_rule_as.rule_resolution.rule.instrument
        if same_rule_as is not None
        else replace(original.reference, delivery_code="2607")
    )
    observation = replace(original, observation_id=EntityId.new("market_observation"), reference=target)
    if same_rule_as is None:
        rule = replace(market.rule_resolution.rule, rule_id=EntityId.new("contract_rule"), instrument=target)
        registry = ContractRuleRegistry(
            EntityId.new("contract_rule_registry"), 1, (rule,), contract_rule_registry_content_sha256((rule,))
        )
    else:
        registry = same_rule_as.contract_rule_registry
    result = ContractRuleResolver(registry).resolve(target, market.trading_date_resolution.trading_date, market.as_of)
    return MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        market.as_of,
        market.trading_date_resolution,
        market.trading_calendar,
        (observation,),
        (resolution(target),),
        registry,
        result,
        manifest((observation,), market.as_of),
        market.schema_version,
        market.quality_policy,
        market.intended_purpose,
    )


@pytest.fixture
def db():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        if connection.execute(text("SELECT to_regclass('fao.grok_operator_review') IS NOT NULL")).scalar_one():
            connection.execute(text("DELETE FROM fao.grok_operator_review"))
        if connection.execute(text("SELECT to_regclass('fao.grok_daily_price_limit') IS NOT NULL")).scalar_one():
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


def test_fixed_account_accept_then_future_quote_and_restart_idempotency(db):
    service = PersistentSimulation()
    account = EntityId.new("simulation_account")
    initial = _market(at(13), at(14))
    strong = _market(at(13), at(14), bid_size="2")
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        first = service.initialize(connection, account, initial.as_of)
        assert first.cash == Decimal("1000000")
        order = service.accept_proposal(
            connection,
            request_key="proposal-1",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
        assert order is not None
        assert (
            service.accept_proposal(
                connection,
                request_key="proposal-1",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            == order
        )
        assert service.consume_snapshot(connection, strong, strong.as_of) == ()
    service = PersistentSimulation()  # fresh process projection
    later_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    later = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    next_quote = _market(later_event, later, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.initialize(connection, account, initial.as_of).cash == Decimal("1000000")
        fills = service.consume_snapshot(connection, next_quote, next_quote.as_of)
        assert len(fills) == 1
        assert fills[0].price == Decimal("6001")
        assert fills[0].fee == Decimal("1")
        state = service.state(connection)
        assert state.cash == Decimal("999999")
        assert state.positions == (("SHFE.AG2606", Decimal("1"), Decimal("6001"), Decimal("15")),)
        assert state.conservation_residual == 0
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, next_quote, next_quote.as_of) == ()
        assert service.state(connection).cash == Decimal("999999")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        with pytest.raises(ValueError, match="re-funding denied"):
            service.initialize(connection, EntityId.new("simulation_account"), initial.as_of)


def test_daily_drawdown_constitution_receives_owner_daily_loss(db):
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-daily-drawdown",
        1,
        "a" * 64,
        Decimal("1000"),
        Decimal("1000000"),
        Decimal("1"),
        Decimal("0.20"),
        max_daily_drawdown=Decimal("10000"),
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        order = PersistentSimulation().accept_proposal(
            connection,
            request_key="daily-drawdown-1",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
        assert order is not None


def test_daily_loss_gate_counts_unrealized_loss_before_any_stop_fill(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-equity-loss", 1, "a" * 64, Decimal("1000"), Decimal("1000000"), Decimal("10"), Decimal("0.2")
    )
    config = ContinuousSimulationConfig(
        maximum_daily_loss_ratio=Decimal("0.00001"), maximum_lots_per_contract=Decimal("2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of, config)
        assert (
            service.accept_proposal(
                connection,
                request_key="equity-first-open",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    opening_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    opening_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(opening_event, opening_now, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert len(service.consume_snapshot(connection, opening, opening_now)) == 1
    mark_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 3, tzinfo=UTC))
    mark_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 4, tzinfo=UTC))
    lower_mark = _market(mark_event, mark_now, bid="6000.0", ask="6002.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, lower_mark, mark_now) == ()
        assert service.state(connection).cash == Decimal("999999")
        assert service.state(connection).positions
        valuation = connection.execute(
            text("SELECT cash,unrealized_pnl,equity FROM fao.grok_simulation_equity_mark WHERE snapshot_id=:id"),
            {"id": lower_mark.snapshot_id.value},
        ).one()
        assert valuation == (Decimal("999999"), Decimal("-15"), Decimal("999984"))
        with pytest.raises(ValueError, match="daily loss budget exceeded"):
            service.accept_proposal(
                connection,
                request_key="equity-second-open",
                proposal=_proposal(lower_mark),
                snapshot=lower_mark,
                constitution=constitution,
                now=lower_mark.as_of,
            )


def test_equal_available_time_uses_later_consumed_quote_not_snapshot_uuid(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-tied-mark", 1, "a" * 64, Decimal("1000"), Decimal("1000000"), Decimal("10"), Decimal("0.2")
    )
    config = ContinuousSimulationConfig(
        maximum_daily_loss_ratio=Decimal("0.00001"), maximum_lots_per_contract=Decimal("2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of, config)
        assert (
            service.accept_proposal(
                connection,
                request_key="tie-first-open",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    opening_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    opening_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    first_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 3, tzinfo=UTC))
    second_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 4, tzinfo=UTC))
    tied_available = RecordedAt(datetime(2026, 8, 24, 14, 0, 5, tzinfo=UTC))
    earlier = _market(first_event, tied_available, bid="6001.0", ask="6003.0", same_rule_as=strong)
    later = _market(second_event, tied_available, bid="6000.0", ask="6002.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            len(
                service.consume_snapshot(
                    connection, _market(opening_event, opening_now, same_rule_as=strong), opening_now
                )
            )
            == 1
        )
        assert service.consume_snapshot(connection, earlier, tied_available) == ()
        assert service.consume_snapshot(connection, later, tied_available) == ()
        marks = connection.execute(
            text("""SELECT snapshot_id,consume_seq FROM fao.grok_simulation_market_mark
            WHERE snapshot_id IN (:first,:second) ORDER BY consume_seq"""),
            {"first": earlier.snapshot_id.value, "second": later.snapshot_id.value},
        ).all()
        assert [item[0] for item in marks] == [earlier.snapshot_id.value, later.snapshot_id.value]
        latest_equity = connection.execute(
            text("""SELECT v.equity FROM fao.grok_simulation_equity_mark v
            JOIN fao.grok_simulation_market_mark m USING (snapshot_id)
            ORDER BY m.consume_seq DESC LIMIT 1""")
        ).scalar_one()
        assert latest_equity == Decimal("999984")
        with pytest.raises(ValueError, match="fresh complete account equity is unavailable"):
            service.accept_proposal(
                connection,
                request_key="tie-old-context",
                proposal=_proposal(earlier),
                snapshot=earlier,
                constitution=constitution,
                now=tied_available,
            )
        with pytest.raises(ValueError, match="daily loss budget exceeded"):
            service.accept_proposal(
                connection,
                request_key="tie-latest-context",
                proposal=_proposal(later),
                snapshot=later,
                constitution=constitution,
                now=tied_available,
            )


def test_other_contract_open_requires_fresh_consumed_mark_for_existing_lot(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-cross-mark", 1, "a" * 64, Decimal("1000"), Decimal("1000000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        assert (
            service.accept_proposal(
                connection,
                request_key="cross-first-open",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    opening_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    opening_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            len(
                service.consume_snapshot(
                    connection, _market(opening_event, opening_now, same_rule_as=strong), opening_now
                )
            )
            == 1
        )
    later_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 34, tzinfo=UTC))
    later_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 35, tzinfo=UTC))
    other = _other_contract_market(_market(later_event, later_now, same_rule_as=strong))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, other, later_now) == ()
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
                {"id": other.snapshot_id.value},
            ).scalar_one()
            == "CONSUMED"
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_equity_mark WHERE snapshot_id=:id"),
                {"id": other.snapshot_id.value},
            ).scalar_one()
            == 0
        )
        assert service.state(connection).positions
        with pytest.raises(ValueError, match="fresh complete account equity is unavailable"):
            service.accept_proposal(
                connection,
                request_key="cross-stale-open",
                proposal=_proposal(other),
                snapshot=other,
                constitution=constitution,
                now=later_now,
            )


def test_working_other_contract_open_is_cancelled_after_floating_daily_loss(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    other_initial = _other_contract_market(strong)
    constitution = RiskConstitution(
        "grok-pending-equity", 1, "a" * 64, Decimal("1000"), Decimal("1000000"), Decimal("10"), Decimal("0.2")
    )
    config = ContinuousSimulationConfig(maximum_daily_loss_ratio=Decimal("0.00001"))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of, config)
        for key, market in (("pending-ag", strong), ("pending-ag2", other_initial)):
            assert (
                service.accept_proposal(
                    connection,
                    request_key=key,
                    proposal=_proposal(market),
                    snapshot=market,
                    constitution=constitution,
                    now=market.as_of,
                )
                is not None
            )
    opening_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    opening_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    lower_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 3, tzinfo=UTC))
    lower_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 4, tzinfo=UTC))
    other_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 5, tzinfo=UTC))
    other_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            len(
                service.consume_snapshot(
                    connection, _market(opening_event, opening_now, same_rule_as=strong), opening_now
                )
            )
            == 1
        )
        lower = _market(lower_event, lower_now, bid="6000.0", ask="6002.0", same_rule_as=strong)
        assert service.consume_snapshot(connection, lower, lower_now) == ()
        other_later = _other_contract_market(
            _market(other_event, other_now, same_rule_as=strong), same_rule_as=other_initial
        )
        assert service.consume_snapshot(connection, other_later, other_now) == ()
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE request_key='pending-ag2'")
            ).scalar_one()
            == "CANCELLED"
        )
        assert service.state(connection).positions == (("SHFE.AG2606", Decimal("1"), Decimal("6001"), Decimal("15")),)


def test_skipped_unproven_trading_day_cannot_reuse_old_equity_as_baseline(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-gap-mark", 1, "a" * 64, Decimal("1000"), Decimal("1000000"), Decimal("10"), Decimal("0.2")
    )
    config = ContinuousSimulationConfig(maximum_lots_per_contract=Decimal("2"))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of, config)
        assert (
            service.accept_proposal(
                connection,
                request_key="gap-first-open",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    opening_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    opening_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            len(
                service.consume_snapshot(
                    connection, _market(opening_event, opening_now, same_rule_as=strong), opening_now
                )
            )
            == 1
        )
    gap = _next_day_market(strong, "2026-08-27", bid="6000.0", ask="6002.0", unreviewed_gap=True)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, gap, gap.as_of) == ()
        assert (
            connection.execute(text("SELECT daily_start_equity FROM fao.grok_simulation_account")).scalar_one_or_none()
            is None
        )
        assert service.state(connection).positions
        with pytest.raises(ValueError, match="daily start equity is unavailable"):
            service.accept_proposal(
                connection,
                request_key="gap-second-open",
                proposal=_proposal(gap),
                snapshot=gap,
                constitution=constitution,
                now=gap.as_of,
            )


def test_later_incomplete_mark_invalidates_prior_day_equity_even_with_earlier_quote_time(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    other_initial = _other_contract_market(strong)
    constitution = RiskConstitution(
        "grok-late-partial-mark", 1, "a" * 64, Decimal("1000"), Decimal("1000000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        for key, market in (("late-ag", strong), ("late-ag2", other_initial)):
            assert (
                service.accept_proposal(
                    connection,
                    request_key=key,
                    proposal=_proposal(market),
                    snapshot=market,
                    constitution=constitution,
                    now=market.as_of,
                )
                is not None
            )
    first_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    first_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    second_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 3, tzinfo=UTC))
    second_as_of = RecordedAt(datetime(2026, 8, 24, 14, 0, 4, tzinfo=UTC))
    second_processed = RecordedAt(datetime(2026, 8, 24, 14, 0, 25, tzinfo=UTC))
    third_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 5, tzinfo=UTC))
    third_as_of = RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC))
    third_processed = RecordedAt(datetime(2026, 8, 24, 14, 0, 36, tzinfo=UTC))
    second = _other_contract_market(
        _market(second_event, second_as_of, same_rule_as=strong), same_rule_as=other_initial
    )
    third = _market(third_event, third_as_of, bid="6000.0", ask="6002.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            len(service.consume_snapshot(connection, _market(first_event, first_now, same_rule_as=strong), first_now))
            == 1
        )
        assert len(service.consume_snapshot(connection, second, second_processed)) == 1
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_equity_mark WHERE snapshot_id=:id"),
                {"id": second.snapshot_id.value},
            ).scalar_one()
            == 1
        )
        assert service.consume_snapshot(connection, third, third_processed) == ()
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_equity_mark WHERE snapshot_id=:id"),
                {"id": third.snapshot_id.value},
            ).scalar_one()
            == 0
        )
    next_day = _next_day_market(strong, bid="6000.0", ask="6002.0")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, next_day, next_day.as_of) == ()
        assert service.state(connection).positions
        assert (
            connection.execute(text("SELECT daily_start_equity FROM fao.grok_simulation_account")).scalar_one_or_none()
            is None
        )


@pytest.mark.parametrize(
    ("open_allowed", "new_open_from", "close_only_from", "error"),
    (
        (False, "2026-08-28", "2026-08-29", "contract rule forbids opening"),
        (True, "2026-08-25", "2026-08-29", "contract forbids new opening"),
        (True, "2026-08-24", "2026-08-25", "contract is close-only"),
    ),
)
def test_owner_rejects_open_when_exact_rule_forbids_it(db, open_allowed, new_open_from, close_only_from, error):
    service = PersistentSimulation()
    market = _market(at(13), at(14))
    original = market.rule_resolution.rule
    restricted = replace(
        original,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        offset_rules=OffsetRules(open_allowed, True, True),
        delivery_restrictions=DeliveryRestrictions(
            TradingDate.parse(new_open_from), TradingDate.parse(close_only_from)
        ),
    )
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"),
        2,
        (restricted,),
        contract_rule_registry_content_sha256((restricted,)),
    )
    rule_resolution = ContractRuleResolver(registry).resolve(
        restricted.instrument, market.trading_date_resolution.trading_date, market.as_of
    )
    restricted_market = MarketSnapshot.freeze(
        market.snapshot_id,
        market.as_of,
        market.trading_date_resolution,
        market.trading_calendar,
        market.observations,
        market.reference_resolutions,
        registry,
        rule_resolution,
        market.dataset_manifest,
        market.schema_version,
        market.quality_policy,
        market.intended_purpose,
    )
    assert restricted_market.eligible_for(restricted_market.intended_purpose) is None
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), restricted_market.as_of)
        with pytest.raises(ValueError, match=error):
            service.accept_proposal(
                connection,
                request_key="forbidden-open",
                proposal=_proposal(restricted_market),
                snapshot=restricted_market,
                constitution=constitution,
                now=restricted_market.as_of,
            )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 0
        assert service.state(connection).cash == Decimal("1000000")


def test_owner_open_requires_separately_reviewed_next_session_rule_without_side_effects(db):
    base = _market(at(13), at(14))
    next_calendar = _next_day_market(base).trading_calendar
    current = replace(
        base.rule_resolution.rule,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-08-26")),
    )

    def dated_market(rules):
        registry = ContractRuleRegistry(
            EntityId.new("contract_rule_registry"),
            3,
            rules,
            contract_rule_registry_content_sha256(rules),
        )
        resolved = ContractRuleResolver(registry).resolve(
            current.instrument, base.trading_date_resolution.trading_date, base.as_of
        )
        calendar_date = TradingDateService(next_calendar).resolve(
            current.instrument.variety, ShanghaiTimestamp.from_iso("2026-08-24T21:10:00+08:00"), base.as_of
        )
        return MarketSnapshot.freeze(
            EntityId.new("market_snapshot"),
            base.as_of,
            calendar_date,
            next_calendar,
            base.observations,
            base.reference_resolutions,
            registry,
            resolved,
            base.dataset_manifest,
            base.schema_version,
            base.quality_policy,
            base.intended_purpose,
        )

    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    unavailable = dated_market((current,))
    service = PersistentSimulation()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), unavailable.as_of)
        with pytest.raises(ValueError, match="lacks approved next-session exact rule"):
            service.accept_proposal(
                connection,
                request_key="no-next-rule",
                proposal=_proposal(unavailable),
                snapshot=unavailable,
                constitution=constitution,
                now=unavailable.as_of,
            )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 0
        assert service.state(connection).cash == Decimal("1000000")

        tomorrow = replace(
            current,
            rule_id=EntityId.new("contract_rule"),
            version=3,
            effective=RuleEffectiveInterval(TradingDate.parse("2026-08-26"), TradingDate.parse("2026-08-27")),
            price_limits=replace(
                current.price_limits, upper_limit=replace(current.price_limits.upper_limit, amount=Decimal("7100.0"))
            ),
        )
        approved = dated_market((current, tomorrow))
        assert (
            service.accept_proposal(
                connection,
                request_key="reviewed-next-rule",
                proposal=_proposal(approved),
                snapshot=approved,
                constitution=constitution,
                now=approved.as_of,
            )
            is not None
        )


def test_failed_open_does_not_cancel_an_existing_expired_order(db):
    service = PersistentSimulation()
    initial = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), initial.as_of)
        assert (
            service.accept_proposal(
                connection,
                request_key="existing-expiring-order",
                proposal=_proposal(initial),
                snapshot=initial,
                constitution=constitution,
                now=initial.as_of,
            )
            is not None
        )

    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 31, tzinfo=UTC))
    later_at = RecordedAt(datetime(2026, 8, 24, 14, 0, 32, tzinfo=UTC))
    later = _market(event, later_at, same_rule_as=initial)
    expiring_rule = replace(
        later.rule_resolution.rule,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-25"), TradingDate.parse("2026-08-28")),
    )
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"),
        2,
        (expiring_rule,),
        contract_rule_registry_content_sha256((expiring_rule,)),
    )
    resolved = ContractRuleResolver(registry).resolve(
        expiring_rule.instrument, later.trading_date_resolution.trading_date, later.as_of
    )
    rejected = MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        later.as_of,
        later.trading_date_resolution,
        later.trading_calendar,
        later.observations,
        later.reference_resolutions,
        registry,
        resolved,
        later.dataset_manifest,
        later.schema_version,
        later.quality_policy,
        later.intended_purpose,
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        prior = connection.execute(
            text("SELECT status, expires_at FROM fao.grok_simulation_order WHERE request_key='existing-expiring-order'")
        ).one()
        assert prior.status == "WORKING" and prior.expires_at <= later_at.value
        with pytest.raises(ValueError, match="lacks approved next-session exact rule"):
            service.accept_proposal(
                connection,
                request_key="rejected-after-expiry",
                proposal=_proposal(rejected),
                snapshot=rejected,
                constitution=constitution,
                now=rejected.as_of,
            )
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE request_key='existing-expiring-order'")
            ).scalar_one()
            == "WORKING"
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 1
        assert service.state(connection).cash == Decimal("1000000")


@pytest.mark.parametrize("cancelled_monday_schedule", (False, True))
def test_owner_rejects_friday_open_when_next_session_is_absent_after_holiday(db, cancelled_monday_schedule):
    base = snapshot()
    friday_event = RecordedAt(datetime(2026, 8, 28, 6, 0, 1, tzinfo=UTC))
    friday_as_of = RecordedAt(datetime(2026, 8, 28, 6, 0, 2, tzinfo=UTC))
    observation = replace(
        quote(event=friday_event, available=friday_as_of, ingested=friday_as_of),
        bid_size=Quantity("2", "lot", 0),
    )
    # Monday is explicitly closed; the next actual session would be Tuesday,
    # but this release contains no Tuesday schedule. Saturday is not a proxy.
    original_calendar = base.trading_calendar
    schedules = original_calendar.schedules
    supersedes = ()
    if cancelled_monday_schedule:
        monday_phase = SessionPhaseOccurrence(
            SessionPhase.CONTINUOUS,
            ShanghaiTimestamp.from_iso("2026-08-31T13:30:00+08:00"),
            ShanghaiTimestamp.from_iso("2026-08-31T15:00:00+08:00"),
        )
        monday = TradingDaySchedule(
            base.trading_date_resolution.schedule.exchange,
            base.trading_date_resolution.schedule.variety,
            TradingDate.parse("2026-08-31"),
            (TradingSessionOccurrence("DAY", (monday_phase,)),),
            ShanghaiTimestamp.from_iso("2026-08-27T08:00:00+08:00"),
            1,
            provenance(),
            EntityId.new("trading_calendar_revision"),
        )
        schedules += (monday,)
        supersedes = (monday.revision_id,)
    holiday_provenance = ReferenceProvenance(
        "calendar://reviewed/holiday",
        RecordedAt(datetime(2026, 8, 27, 1, 0, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 27, 0, 0, tzinfo=UTC)),
        "holiday-v2",
    )
    holiday = CalendarClosure(
        base.trading_date_resolution.schedule.exchange,
        date(2026, 8, 31),
        ClosureKind.HOLIDAY,
        ShanghaiTimestamp.from_iso("2026-08-27T08:00:00+08:00"),
        2 if cancelled_monday_schedule else 1,
        holiday_provenance,
        EntityId.new("trading_calendar_revision"),
        supersedes,
    )
    closures = original_calendar.closures + (holiday,)
    calendar = TradingCalendar(
        EntityId.new("trading_calendar"),
        original_calendar.release_version + 1,
        schedules,
        closures,
        original_calendar.reference_events,
        trading_calendar_content_sha256(schedules, closures, original_calendar.reference_events),
    )
    rule = replace(
        base.rule_resolution.rule,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        last_trading_date=TradingDate.parse("2026-09-15"),
        delivery_restrictions=DeliveryRestrictions(TradingDate.parse("2026-09-10"), TradingDate.parse("2026-09-14")),
    )
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"), 2, (rule,), contract_rule_registry_content_sha256((rule,))
    )
    date_result = TradingDateService(calendar).resolve(
        rule.instrument.variety, ShanghaiTimestamp.from_iso("2026-08-28T14:00:01+08:00"), friday_as_of
    )
    rule_result = ContractRuleResolver(registry).resolve(rule.instrument, date_result.trading_date, friday_as_of)
    market = MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        friday_as_of,
        date_result,
        calendar,
        (observation,),
        (resolution(observation.reference),),
        registry,
        rule_result,
        manifest((observation,), friday_as_of),
        base.schema_version,
        policy(),
        base.intended_purpose,
    )
    assert market.eligible_for(market.intended_purpose) is None
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    service = PersistentSimulation()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), market.as_of)
        with pytest.raises(ValueError, match="lacks a visible next trading session"):
            service.accept_proposal(
                connection,
                request_key="friday-missing-next-session",
                proposal=_proposal(market),
                snapshot=market,
                constitution=constitution,
                now=market.as_of,
            )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 0
        assert service.state(connection).cash == Decimal("1000000")


def test_friday_to_tuesday_open_requires_explicit_monday_holiday(db):
    base = snapshot()
    friday_event = RecordedAt(datetime(2026, 8, 28, 6, 0, 1, tzinfo=UTC))
    friday_as_of = RecordedAt(datetime(2026, 8, 28, 6, 0, 2, tzinfo=UTC))
    observation = replace(
        quote(event=friday_event, available=friday_as_of, ingested=friday_as_of),
        bid_size=Quantity("2", "lot", 0),
    )
    existing = base.trading_date_resolution.schedule
    tuesday = TradingDaySchedule(
        existing.exchange,
        existing.variety,
        TradingDate.parse("2026-09-01"),
        (
            TradingSessionOccurrence(
                "DAY",
                (
                    SessionPhaseOccurrence(
                        SessionPhase.CONTINUOUS,
                        ShanghaiTimestamp.from_iso("2026-09-01T13:30:00+08:00"),
                        ShanghaiTimestamp.from_iso("2026-09-01T15:00:00+08:00"),
                    ),
                ),
            ),
        ),
        ShanghaiTimestamp.from_iso("2026-08-27T08:00:00+08:00"),
        1,
        provenance(),
        EntityId.new("trading_calendar_revision"),
    )
    schedules = base.trading_calendar.schedules + (tuesday,)
    monday_holiday = CalendarClosure(
        existing.exchange,
        date(2026, 8, 31),
        ClosureKind.HOLIDAY,
        ShanghaiTimestamp.from_iso("2026-08-27T08:00:00+08:00"),
        1,
        provenance(),
        EntityId.new("trading_calendar_revision"),
    )
    rule = replace(
        base.rule_resolution.rule,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-01"), TradingDate.parse("2026-09-02")),
        last_trading_date=TradingDate.parse("2026-09-15"),
        delivery_restrictions=DeliveryRestrictions(TradingDate.parse("2026-09-10"), TradingDate.parse("2026-09-14")),
    )
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"), 2, (rule,), contract_rule_registry_content_sha256((rule,))
    )

    def market(holiday: bool):
        closures = base.trading_calendar.closures + ((monday_holiday,) if holiday else ())
        calendar = TradingCalendar(
            EntityId.new("trading_calendar"),
            base.trading_calendar.release_version + 1,
            schedules,
            closures,
            base.trading_calendar.reference_events,
            trading_calendar_content_sha256(schedules, closures, base.trading_calendar.reference_events),
        )
        dated = TradingDateService(calendar).resolve(
            rule.instrument.variety, ShanghaiTimestamp.from_iso("2026-08-28T14:00:01+08:00"), friday_as_of
        )
        resolved = ContractRuleResolver(registry).resolve(rule.instrument, dated.trading_date, friday_as_of)
        return MarketSnapshot.freeze(
            EntityId.new("market_snapshot"),
            friday_as_of,
            dated,
            calendar,
            (observation,),
            (resolution(observation.reference),),
            registry,
            resolved,
            manifest((observation,), friday_as_of),
            base.schema_version,
            policy(),
            base.intended_purpose,
        )

    missing = market(False)
    approved = market(True)
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    service = PersistentSimulation()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), friday_as_of)
        with pytest.raises(ValueError, match="unproven calendar gap"):
            service.accept_proposal(
                connection,
                request_key="friday-without-holiday-review",
                proposal=_proposal(missing),
                snapshot=missing,
                constitution=constitution,
                now=friday_as_of,
            )
        assert (
            service.accept_proposal(
                connection,
                request_key="friday-reviewed-monday-holiday",
                proposal=_proposal(approved),
                snapshot=approved,
                constitution=constitution,
                now=friday_as_of,
            )
            is not None
        )


def test_daily_drawdown_constitution_rejects_after_realized_same_day_loss(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-daily-drawdown",
        1,
        "a" * 64,
        Decimal("1000"),
        Decimal("1000000"),
        Decimal("1"),
        Decimal("0.20"),
        max_daily_drawdown=Decimal("40"),
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        assert (
            service.accept_proposal(
                connection,
                request_key="drawdown-open",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    open_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)), open_now, same_rule_as=strong)
    exit_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC))
    exiting = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC)),
        exit_now,
        bid="5998.0",
        ask="6000.0",
        same_rule_as=strong,
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert len(service.consume_snapshot(connection, opening, open_now)) == 1
        assert len(service.consume_snapshot(connection, exiting, exit_now)) == 1
        assert service.state(connection).cash == Decimal("999953")  # daily drawdown 47 > 40
    retry_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 9, tzinfo=UTC))
    retry = _market(RecordedAt(datetime(2026, 8, 24, 14, 0, 8, tzinfo=UTC)), retry_now, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        with pytest.raises(ValueError, match="owner risk engine did not approve"):
            service.accept_proposal(
                connection,
                request_key="drawdown-reopen",
                proposal=_proposal(retry),
                snapshot=retry,
                constitution=constitution,
                now=retry_now,
            )
        assert service.state(connection).pending_orders == 0


def test_rollback_replays_one_event_without_duplicate_ledger(db):
    service = PersistentSimulation()
    account = EntityId.new("simulation_account")
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, account, strong.as_of)
        service.accept_proposal(
            connection,
            request_key="rollback-proposal",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
    later_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    later = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    next_quote = _market(later_event, later, same_rule_as=strong)
    with pytest.raises(RuntimeError, match="simulated crash"):
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            assert len(service.consume_snapshot(connection, next_quote, later)) == 1
            raise RuntimeError("simulated crash")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.state(connection).cash == Decimal("1000000")
        assert len(service.consume_snapshot(connection, next_quote, later)) == 1
        assert service.state(connection).cash == Decimal("999999")
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == 1


def test_account_projection_rejects_a_drifted_ledger(db):
    service = PersistentSimulation()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), at(14))
        connection.execute(text("UPDATE fao.grok_simulation_account SET cash=cash+1"))
        with pytest.raises(ValueError, match="cash conservation"):
            service.state(connection)


def test_delayed_retry_and_no_trade_request_key_remain_idempotent(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    neutral = _market(at(13), at(14), bid_size="1")
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), at(14))
        order = service.accept_proposal(
            connection,
            request_key="delayed-retry",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
        assert order is not None
        assert (
            service.accept_proposal(
                connection,
                request_key="neutral",
                proposal=_proposal(neutral),
                snapshot=neutral,
                constitution=constitution,
                now=neutral.as_of,
            )
            is None
        )
    much_later = RecordedAt(datetime(2026, 8, 24, 15, 0, 0, tzinfo=UTC))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            service.accept_proposal(
                connection,
                request_key="delayed-retry",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=much_later,
            )
            == order
        )
        assert (
            service.accept_proposal(
                connection,
                request_key="neutral",
                proposal=_proposal(neutral),
                snapshot=neutral,
                constitution=constitution,
                now=much_later,
            )
            is None
        )
        with pytest.raises(ValueError, match="different proposal content"):
            service.accept_proposal(
                connection,
                request_key="neutral",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=much_later,
            )


def test_expired_recovery_event_is_skipped_with_cursor_and_out_of_order_is_recorded(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), at(14))
        service.accept_proposal(
            connection,
            request_key="stale-quote",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
    e1 = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    a1 = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    old_quote = _market(e1, a1, same_rule_as=strong)
    late = RecordedAt(datetime(2026, 8, 24, 14, 1, 0, tzinfo=UTC))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, old_quote, late) == ()
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
                {"id": old_quote.snapshot_id.value},
            ).scalar_one()
            == "SKIPPED_STALE"
        )
    e2 = RecordedAt(datetime(2026, 8, 24, 14, 1, 1, tzinfo=UTC))
    a2 = RecordedAt(datetime(2026, 8, 24, 14, 1, 2, tzinfo=UTC))
    newer = _market(e2, a2, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, newer, a2) == ()
        assert service.state(connection).positions == ()
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE request_key='stale-quote'")
            ).scalar_one()
            == "CANCELLED"
        )
    # A second snapshot with a duplicate source timestamp and different price
    # is recorded explicitly, never consumed into a retrograde stop/fill.
    a3 = RecordedAt(datetime(2026, 8, 24, 14, 1, 3, tzinfo=UTC))
    drifting = _market(e2, a3, bid="5998.0", ask="6000.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, drifting, a3) == ()
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
                {"id": drifting.snapshot_id.value},
            ).scalar_one()
            == "SKIPPED_OUT_OF_ORDER"
        )
        assert service.state(connection).positions == ()


def test_protection_requires_later_source_quote_and_uses_current_exit_fee(db):
    service = PersistentSimulation()
    account = EntityId.new("simulation_account")
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, account, strong.as_of)
        service.accept_proposal(
            connection,
            request_key="protect",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
    open_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    open_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(open_event, open_now, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert len(service.consume_snapshot(connection, opening, open_now)) == 1
    # Delayed stale source observation acquired after the position was opened:
    # neither an old stop trigger nor a fabricated retroactive fill is allowed.
    delayed_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, 500000, tzinfo=UTC))
    delayed_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 5, tzinfo=UTC))
    delayed = _market(delayed_event, delayed_now, bid="5998.0", ask="6000.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, delayed, delayed_now) == ()
        assert service.state(connection).positions
    exit_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC))
    exit_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC))
    exiting = _market(exit_event, exit_now, bid="5998.0", ask="6000.0", same_rule_as=strong, close_today_fee="3.00")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        closed = service.consume_snapshot(connection, exiting, exit_now)
        assert len(closed) == 1
        assert closed[0].price == Decimal("5998")
        assert closed[0].fee == Decimal("3")
        state = service.state(connection)
        assert state.positions == ()
        assert state.realized_pnl == Decimal("-45")
        assert state.cash == Decimal("999951")  # -45 PnL -1 open fee -3 close fee
        fill_rule = connection.execute(
            text("SELECT rule_id,rule_version FROM fao.grok_simulation_fill WHERE fill_id=:id"),
            {"id": closed[0].fill_id.value},
        ).one()
        assert fill_rule[0] == exiting.rule_resolution.rule.rule_id.value
        assert fill_rule[1] == 2


def test_new_trading_day_baseline_precedes_first_stop_fill_and_blocks_next_risk(db):
    service = PersistentSimulation()
    account = EntityId.new("simulation_account")
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    config = ContinuousSimulationConfig(maximum_daily_loss_ratio=Decimal("0.00001"))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, account, strong.as_of, config)
        service.accept_proposal(
            connection,
            request_key="day-one-open",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(event, now, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert len(service.consume_snapshot(connection, opening, now)) == 1
    next_day = _next_day_market(strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert len(service.consume_snapshot(connection, next_day, next_day.as_of)) == 1
        daily = connection.execute(
            text("""SELECT daily_trading_date,daily_start_equity,cash
            FROM fao.grok_simulation_account""")
        ).one()
        assert daily[0].isoformat() == "2026-08-26"
        assert daily[1] == Decimal("999969")  # prior day's exit-side equity, frozen before today's stop
        assert daily[2] == Decimal("999953")  # -45 realized -1 exit fee
        with pytest.raises(ValueError, match="daily loss budget exceeded"):
            service.accept_proposal(
                connection,
                request_key="risk-after-stop",
                proposal=_proposal(next_day),
                snapshot=next_day,
                constitution=constitution,
                now=next_day.as_of,
            )


def test_partial_protection_continues_on_a_later_quote_without_opening_a_reverse_lot(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        assert (
            service.accept_proposal(
                connection,
                request_key="partial-stop",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    first_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    first_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(first_event, first_now, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert len(service.consume_snapshot(connection, opening, first_now)) == 1
    for second in (6, 9):
        event = RecordedAt(datetime(2026, 8, 24, 14, 0, second, tzinfo=UTC))
        now = RecordedAt(datetime(2026, 8, 24, 14, 0, second + 1, tzinfo=UTC))
        exiting = _market(event, now, bid="5998.0", ask="6000.0", bid_size="0.5", same_rule_as=strong)
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            fills = service.consume_snapshot(connection, exiting, now)
            assert len(fills) == 1
            assert fills[0].quantity == Decimal("0.5")
            assert service.state(connection).positions == (
                () if second == 9 else (("SHFE.AG2606", Decimal("0.5"), Decimal("6001"), Decimal("15")),)
            )
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == (
                0 if second == 9 else 1
            )
            assert service.state(connection).pending_orders == 0


def test_rebuilt_snapshot_of_same_observation_is_idempotent(db):
    service = PersistentSimulation()
    market = _market(at(13), at(14))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), market.as_of)
        assert service.consume_snapshot(connection, market, market.as_of) == ()
    rebuilt = replace(market, snapshot_id=EntityId.new("market_snapshot"))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, rebuilt, rebuilt.as_of) == ()
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 1


def test_pending_margin_is_reserved_before_a_second_proposal(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    account = EntityId.new("simulation_account")
    proposal = _proposal(strong)
    owner = owner_materialize_trade_plan(proposal, strong, account_id=account, now=strong.as_of)
    assert owner.plan is not None
    rule = strong.rule_resolution.rule
    margin = (
        owner.plan.entry_price
        * owner.plan.quantity
        * Decimal(str(rule.multiplier.amount))
        * Decimal(str(rule.margin.initial_ratio.value))
    )
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    config = ContinuousSimulationConfig(
        initial_cash=margin * Decimal("1.5"),
        maximum_single_loss_ratio=Decimal("1"),
        maximum_lots_per_contract=Decimal("2"),
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, account, strong.as_of, config)
        assert (
            service.accept_proposal(
                connection,
                request_key="first-reservation",
                proposal=proposal,
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
        with pytest.raises(ValueError, match="insufficient available cash for margin"):
            service.accept_proposal(
                connection,
                request_key="second-reservation",
                proposal=proposal,
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
        assert service.state(connection).pending_orders == 1


def test_higher_fill_price_cancels_order_if_margin_no_longer_fits(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    account = EntityId.new("simulation_account")
    proposal = _proposal(strong)
    owner = owner_materialize_trade_plan(proposal, strong, account_id=account, now=strong.as_of)
    assert owner.plan is not None
    rule = strong.rule_resolution.rule
    margin = (
        owner.plan.entry_price
        * owner.plan.quantity
        * Decimal(str(rule.multiplier.amount))
        * Decimal(str(rule.margin.initial_ratio.value))
    )
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(
            connection,
            account,
            strong.as_of,
            ContinuousSimulationConfig(
                initial_cash=margin + Decimal("1"),
                maximum_single_loss_ratio=Decimal("1"),
            ),
        )
        assert (
            service.accept_proposal(
                connection,
                request_key="reprice",
                proposal=proposal,
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    available = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    higher = _market(event, available, bid="6000.0", ask="6002.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, higher, available) == ()
        state = service.state(connection)
        assert state.cash == margin + Decimal("1") and state.positions == () and state.pending_orders == 0


def test_repriced_stop_loss_and_late_available_quote_cannot_open_positions(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        assert (
            service.accept_proposal(
                connection,
                request_key="stop-reprice",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    available = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    adverse = _market(event, available, bid="6098.0", ask="6100.0", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, adverse, available) == ()
        assert service.state(connection).positions == ()
        assert service.state(connection).pending_orders == 0


def test_partial_open_cannot_spend_its_unfilled_quantity_reservation(db):
    service = PersistentSimulation()
    strong = _market(at(13), at(14))
    account = EntityId.new("simulation_account")
    proposal = _proposal(strong)
    owner = owner_materialize_trade_plan(proposal, strong, account_id=account, now=strong.as_of)
    assert owner.plan is not None
    rule = strong.rule_resolution.rule
    margin = (
        owner.plan.entry_price
        * owner.plan.quantity
        * Decimal(str(rule.multiplier.amount))
        * Decimal(str(rule.margin.initial_ratio.value))
    )
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(
            connection,
            account,
            strong.as_of,
            ContinuousSimulationConfig(
                initial_cash=margin + Decimal("1"),
                maximum_single_loss_ratio=Decimal("1"),
            ),
        )
        assert (
            service.accept_proposal(
                connection,
                request_key="partial-open-reservation",
                proposal=proposal,
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    available = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    repriced = _market(event, available, bid="6000.0", ask="6002.0", ask_size="0.5", same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, repriced, available) == ()
        assert service.state(connection).positions == ()
        assert service.state(connection).pending_orders == 0

    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            service.accept_proposal(
                connection,
                request_key="late-observation",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 29, tzinfo=UTC))
    available = RecordedAt(datetime(2026, 8, 24, 14, 0, 31, tzinfo=UTC))
    late = _market(event, available, same_rule_as=strong)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert service.consume_snapshot(connection, late, available) == ()
        assert service.state(connection).positions == ()
        assert service.state(connection).pending_orders == 0


def test_new_proposal_releases_expired_order_without_receiving_another_quote(db):
    service = PersistentSimulation()
    initial = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), initial.as_of)
        assert (
            service.accept_proposal(
                connection,
                request_key="orphaned-entry",
                proposal=_proposal(initial),
                snapshot=initial,
                constitution=constitution,
                now=initial.as_of,
            )
            is not None
        )
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 31, tzinfo=UTC))
    available = RecordedAt(datetime(2026, 8, 24, 14, 0, 32, tzinfo=UTC))
    # The quote is a decision context only; the old entry never receives a market event.
    new_context = _market(event, available, same_rule_as=initial)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert (
            service.accept_proposal(
                connection,
                request_key="new-entry",
                proposal=_proposal(new_context),
                snapshot=new_context,
                constitution=constitution,
                now=available,
            )
            is not None
        )
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_simulation_order WHERE request_key='orphaned-entry'")
            ).scalar_one()
            == "CANCELLED"
        )
        assert service.state(connection).pending_orders == 1
