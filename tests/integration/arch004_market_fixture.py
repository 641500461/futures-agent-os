"""Current-clock synthetic facts for isolated ARCH004 owner tests only.

The SQL authorization owner uses its own clock; no production calendar or rule
is inferred from these explicitly synthetic fixtures.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from test_grok_002_simulation_postgresql import (
    ContractFee,
    ContractRuleRegistry,
    ContractRuleResolver,
    FeeBasis,
    MarketSnapshot,
    Money,
    Quantity,
    SessionPhase,
    SessionPhaseOccurrence,
    TradingCalendar,
    TradingDateService,
    TradingDaySchedule,
    TradingSessionOccurrence,
    contract_rule_registry_content_sha256,
    manifest,
    policy,
    provenance,
    quote,
    resolution,
    trading_calendar_content_sha256,
)
from test_market_snapshot_contracts import rule
from futures_agent_os.reference_market_data import RuleEffectiveInterval, SnapshotPurpose
from futures_agent_os.shared_kernel import EntityId, RecordedAt, ShanghaiTimestamp, TradingDate

_BASE = datetime.now(UTC)


def reset_clock() -> None:
    """Each acceptance scenario begins at the SQL owner's actual clock."""
    global _BASE
    _BASE = datetime.now(UTC)


def at(hour: int, minute: int = 0) -> RecordedAt:
    """Keep old relative fixture notation, with seconds around current time."""
    return RecordedAt.from_datetime(_BASE + timedelta(seconds=hour - 14, milliseconds=minute))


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
    instrument_rule=None,
):
    del reviewed_gap
    stamp = available.value.astimezone(ShanghaiTimestamp.from_iso("2026-01-01T00:00:00+08:00").value.tzinfo)
    today = stamp.date()
    original = instrument_rule or (same_rule_as.rule_resolution.rule if same_rule_as is not None else rule())
    old_delivery = original.delivery_restrictions
    # All synthetic rule boundaries are relative to the SQL owner's real clock.
    updated = replace(
        original,
        effective=RuleEffectiveInterval(
            TradingDate(today - timedelta(days=1)), TradingDate(today + timedelta(days=10))
        ),
        last_trading_date=TradingDate(today + timedelta(days=8)),
        delivery_restrictions=replace(
            old_delivery,
            new_open_forbidden_from=TradingDate(today + timedelta(days=6)),
            close_only_from=TradingDate(today + timedelta(days=7)),
        ),
    )
    if instrument_rule is not None or same_rule_as is not None:
        updated = original
    registry = (
        ContractRuleRegistry(
            EntityId.new("contract_rule_registry"), 1, (updated,), contract_rule_registry_content_sha256((updated,))
        )
        if same_rule_as is None
        else same_rule_as.contract_rule_registry
    )
    if close_today_fee is not None:
        prior = registry.rules[0]
        updated = replace(
            prior,
            rule_id=EntityId.new("contract_rule"),
            version=prior.version + 1,
            fees=replace(prior.fees, close_today_fee=ContractFee(FeeBasis.PER_LOT, Money(close_today_fee, "CNY", 2))),
        )
        registry = ContractRuleRegistry(
            EntityId.new("contract_rule_registry"), 1, (updated,), contract_rule_registry_content_sha256((updated,))
        )
    schedules = []
    for offset in range(3):
        target = today + timedelta(days=offset)
        start = ShanghaiTimestamp.from_iso(f"{target}T00:00:00+08:00")
        end = ShanghaiTimestamp.from_iso(f"{target + timedelta(days=1)}T00:00:00+08:00")
        schedules.append(
            TradingDaySchedule(
                original.instrument.variety.exchange,
                original.instrument.variety,
                TradingDate(target),
                (TradingSessionOccurrence("DAY", (SessionPhaseOccurrence(SessionPhase.CONTINUOUS, start, end),)),),
                ShanghaiTimestamp.from_iso(f"{today - timedelta(days=1)}T00:00:00+08:00"),
                1,
                provenance(),
                EntityId.new("trading_calendar_revision"),
            )
        )
    schedules = tuple(schedules)
    calendar = TradingCalendar(
        EntityId.new("trading_calendar"), 1, schedules, (), (), trading_calendar_content_sha256(schedules, (), ())
    )
    resolved = TradingDateService(calendar).resolve(
        original.instrument.variety, ShanghaiTimestamp.from_iso(stamp.isoformat()), available
    )
    observation = replace(
        quote(event=event, available=available, ingested=available),
        reference=original.instrument,
        last_price=replace(original.tick_size, amount=Decimal(bid)),
        bid_price=replace(original.tick_size, amount=Decimal(bid)),
        ask_price=replace(original.tick_size, amount=Decimal(ask)),
        bid_size=Quantity(bid_size, "lot", 1 if Decimal(bid_size) % 1 else 0),
        ask_size=Quantity(ask_size, "lot", 1 if Decimal(ask_size) % 1 else 0),
    )
    rule_result = ContractRuleResolver(registry).resolve(original.instrument, TradingDate(today), available)
    return MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        available,
        resolved,
        calendar,
        (observation,),
        (resolution(observation.reference),),
        registry,
        rule_result,
        manifest((observation,), available),
        observation.schema_version,
        policy(),
        same_rule_as.intended_purpose if same_rule_as else SnapshotPurpose.EXECUTION,
    )
