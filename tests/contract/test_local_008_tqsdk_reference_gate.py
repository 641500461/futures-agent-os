"""Complete rule/calendar references must resolve the same TqSdk Instrument."""

from datetime import UTC, datetime, time
from decimal import Decimal

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_reference_gate import check_tq_reference_release
from futures_agent_os.adapters.tqsdk_readiness import assess_tq_variety_readiness, apply_tq_reference_release
from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
from futures_agent_os.reference_market_data import (
    ContractFee,
    ContractRuleRegistry,
    ContractRuleVersion,
    DeliveryRestrictions,
    FeeBasis,
    FeeSchedule,
    Instrument,
    MarginRequirements,
    OffsetRules,
    PositionTradingLimits,
    PriceLimitRange,
    Rate,
    ReferenceProvenance,
    RuleEffectiveInterval,
    SessionPhase,
    SessionPhaseOccurrence,
    TradingCalendar,
    TradingDaySchedule,
    TradingSessionOccurrence,
    TradingSession,
    contract_rule_registry_content_sha256,
    trading_calendar_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, Money, Price, Quantity, RecordedAt, ShanghaiTimestamp, TradingDate


_ACQUIRED = datetime(2026, 9, 18, 7, 0, tzinfo=UTC)
_AS_OF = RecordedAt.from_datetime(datetime(2026, 9, 18, 7, 0, 1, tzinfo=UTC))


def _candidate() -> TqContractMetadataCandidate:
    return TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        datetime(2026, 9, 18, 6, 59, 59, tzinfo=UTC),
        _ACQUIRED,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        datetime(2027, 1, 14, tzinfo=UTC),
        (("day", "09:00:00", "15:00:00"),),
    )


def _rule(registry_instrument):
    provenance = ReferenceProvenance("evidence://operator/rules/v1", RecordedAt.from_datetime(_ACQUIRED))
    return ContractRuleVersion(
        EntityId.deterministic("contract_rule", "DCE.I2701:operator-v1"),
        registry_instrument,
        RuleEffectiveInterval(TradingDate.parse("2026-08-01"), TradingDate.parse("2027-02-01")),
        1,
        provenance,
        Quantity("100", "tonne/lot", 0),
        Price("0.5", "CNY", "CNY/tonne", 1),
        Quantity("1", "lot", 0),
        MarginRequirements(Rate("0.20", 2), Rate("0.15", 2)),
        FeeSchedule(
            ContractFee(FeeBasis.PER_LOT, Money("10.00", "CNY", 2)),
            ContractFee(FeeBasis.PER_LOT, Money("10.00", "CNY", 2)),
            ContractFee(FeeBasis.PER_LOT, Money("10.00", "CNY", 2)),
        ),
        PriceLimitRange(Price("650.0", "CNY", "CNY/tonne", 1), Price("750.0", "CNY", "CNY/tonne", 1)),
        (TradingSession("DAY", time(9), time(15)),),
        TradingDate.parse("2027-01-14"),
        DeliveryRestrictions(TradingDate.parse("2027-01-10"), TradingDate.parse("2027-01-14")),
        PositionTradingLimits(Quantity("5000", "lot", 0), Quantity("1000", "lot", 0), Quantity("5000", "lot", 0)),
        OffsetRules(True, True, False),
    )


def _calendar(registry_instrument: Instrument) -> TradingCalendar:
    provenance = ReferenceProvenance("evidence://operator/calendar/v1", RecordedAt.parse("2026-08-01T00:00:00Z"))
    schedule = TradingDaySchedule(
        registry_instrument.exchange,
        registry_instrument.variety,
        TradingDate.parse("2026-08-25"),
        (
            TradingSessionOccurrence(
                "DAY",
                (
                    SessionPhaseOccurrence(
                        SessionPhase.CONTINUOUS,
                        ShanghaiTimestamp.from_iso("2026-08-25T09:00:00+08:00"),
                        ShanghaiTimestamp.from_iso("2026-08-25T15:00:00+08:00"),
                    ),
                ),
            ),
        ),
        ShanghaiTimestamp.from_iso("2026-08-01T08:00:00+08:00"),
        1,
        provenance,
        EntityId.deterministic("trading_calendar_revision", "DCE.I:2026-08-25:v1"),
    )
    return TradingCalendar(
        EntityId.deterministic("trading_calendar", "operator-calendar-v1"),
        1,
        (schedule,),
        (),
        (),
        trading_calendar_content_sha256((schedule,), (), ()),
    )


def test_reference_gate_binds_actual_instrument_rule_and_calendar() -> None:
    candidate = _candidate()
    instruments = build_tq_instrument_registry((candidate,))
    resolved = instruments.resolve(candidate.actual_contract, _AS_OF)
    target = resolved.target
    assert isinstance(target, Instrument)
    rule = _rule(target)
    rules = ContractRuleRegistry(
        EntityId.deterministic("contract_rule_registry", "operator-rules-v1"),
        1,
        (rule,),
        contract_rule_registry_content_sha256((rule,)),
    )
    result = check_tq_reference_release(
        candidate,
        instrument_registry=instruments,
        rule_registry=rules,
        trading_calendar=_calendar(target),
        market_time=ShanghaiTimestamp.from_iso("2026-08-25T09:30:00+08:00"),
        as_of=_AS_OF,
    )
    assert result.ready is True
    assert result.instrument_ready is True
    assert result.rule_ready is True
    assert result.calendar_ready is True
    assert result.trading_date == "2026-08-25"
    assert result.to_dict()["blockers"] == []
    grant = TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset(("DCE.I",)),
        frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)),
        "evidence://operator/provider-terms/v1",
        "a" * 64,
        RecordedAt.from_datetime(_ACQUIRED),
        RecordedAt.parse("2026-09-19T00:00:00Z"),
        False,
        "LOCAL_ONLY",
    )
    layered = apply_tq_reference_release(assess_tq_variety_readiness(candidate, grants=(grant,), as_of=_AS_OF), result)
    assert layered.rules_eligible is True
    assert layered.decision_eligible is True
    assert layered.unresolved_rule_fields == ()


def test_reference_gate_rejects_rule_or_calendar_gap() -> None:
    candidate = _candidate()
    instruments = build_tq_instrument_registry((candidate,))
    resolved = instruments.resolve(candidate.actual_contract, _AS_OF)
    target = resolved.target
    assert isinstance(target, Instrument)
    empty_rules = ContractRuleRegistry(
        EntityId.deterministic("contract_rule_registry", "empty"),
        1,
        (),
        contract_rule_registry_content_sha256(()),
    )
    result = check_tq_reference_release(
        candidate,
        instrument_registry=instruments,
        rule_registry=empty_rules,
        trading_calendar=_calendar(target),
        market_time=ShanghaiTimestamp.from_iso("2026-08-25T09:30:00+08:00"),
        as_of=_AS_OF,
    )
    assert result.ready is False
    assert "rule:RULE_MISSING" in result.blockers

    no_calendar = check_tq_reference_release(
        candidate,
        instrument_registry=instruments,
        rule_registry=empty_rules,
        trading_calendar=_calendar(target),
        market_time=ShanghaiTimestamp.from_iso("2026-08-25T18:00:00+08:00"),
        as_of=_AS_OF,
    )
    assert no_calendar.ready is False
    assert any(item.startswith("calendar:") for item in no_calendar.blockers)
