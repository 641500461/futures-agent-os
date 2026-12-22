"""The dated October candidate parses but grants no new simulation risk."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import load_tq_dynamic_rule_release
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.shared_kernel import RecordedAt, TradingDate


_CANDIDATE = (
    Path(__file__).resolve().parents[2]
    / "evidence/grok-006/candidates/shfe-ag-au-2612-2026-10-08-09-close-only-dynamic-v1.json"
)
_DAY_ONLY_CANDIDATE = (
    Path(__file__).resolve().parents[2]
    / "evidence/grok-006/candidates/shfe-ag-au-2612-2026-10-08-close-only-dynamic-v2.json"
)
_AS_OF = RecordedAt.parse("2026-10-08T00:15:00Z")


def _registry():
    acquired = datetime(2026, 10, 7, 16, 0, tzinfo=UTC)
    expiry = datetime(2026, 12, 16, 0, 0, tzinfo=UTC)
    candidates = (
        TqContractMetadataCandidate(
            "KQ.m@SHFE.ag",
            "SHFE.ag2612",
            acquired,
            acquired,
            Decimal("1"),
            0,
            15,
            Decimal("1"),
            Decimal("2"),
            1,
            expiry,
            (("day", "09:00:00", "15:00:00"),),
        ),
        TqContractMetadataCandidate(
            "KQ.m@SHFE.au",
            "SHFE.au2612",
            acquired,
            acquired,
            Decimal("0.02"),
            2,
            1000,
            Decimal("1"),
            Decimal("2"),
            1,
            expiry,
            (("day", "09:00:00", "15:00:00"),),
        ),
    )
    return build_tq_instrument_registry(candidates)


def test_october_candidate_loads_both_exact_contracts_for_both_dates() -> None:
    registry = _registry()
    release = load_tq_dynamic_rule_release(_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    assert release.release_version == 5
    assert {rule.instrument.reference_id for rule in release.rules} == {"SHFE.AG2612", "SHFE.AU2612"}
    assert release.policy.source_ref == "tqsdk:quote:v1"
    for contract in ("SHFE.AG2612", "SHFE.AU2612"):
        instrument = registry.resolve(contract, _AS_OF).target
        for day in ("2026-10-08", "2026-10-09"):
            rule = release.rule_for(instrument, TradingDate.parse(day), _AS_OF)
            assert rule.offset_rules.open_allowed is False
            assert rule.offset_rules.close_allowed is True
            assert rule.offset_rules.close_today_allowed is True
            assert rule.delivery_restrictions.new_open_forbidden_from.value <= TradingDate.parse(day).value
            assert rule.delivery_restrictions.close_only_from.value <= TradingDate.parse(day).value


def test_october_candidate_cannot_cover_future_open_protection() -> None:
    registry = _registry()
    release = load_tq_dynamic_rule_release(_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    horizon = TradingDate.parse("2026-12-15")
    assert release.policy.covers(horizon, _AS_OF) is False
    for contract in ("SHFE.AG2612", "SHFE.AU2612"):
        instrument = registry.resolve(contract, _AS_OF).target
        with pytest.raises(ValueError, match="reviewed economics or dynamic daily-limit policy unavailable"):
            release.rule_for(instrument, horizon, _AS_OF)


def test_day_only_close_candidate_expires_before_night_trading_date() -> None:
    registry = _registry()
    release = load_tq_dynamic_rule_release(_DAY_ONLY_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    assert release.release_version == 5
    for contract in ("SHFE.AG2612", "SHFE.AU2612"):
        instrument = registry.resolve(contract, _AS_OF).target
        rule = release.rule_for(instrument, TradingDate.parse("2026-10-08"), _AS_OF)
        assert not rule.offset_rules.open_allowed
        assert rule.offset_rules.close_allowed and rule.offset_rules.close_today_allowed
        with pytest.raises(ValueError, match="reviewed economics or dynamic daily-limit policy unavailable"):
            release.rule_for(instrument, TradingDate.parse("2026-10-09"), _AS_OF)
