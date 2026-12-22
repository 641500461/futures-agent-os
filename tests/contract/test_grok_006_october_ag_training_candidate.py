"""The October training profile preserves v5 and bounds new risk to one AG lot."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters.grok_simulation_runtime import TqCaptureSource
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import load_tq_dynamic_rule_release
from futures_agent_os.shared_kernel import RecordedAt, TradingDate
from test_grok_006_october_close_only_candidate import _DAY_ONLY_CANDIDATE, _registry


_CANDIDATE = (
    Path(__file__).resolve().parents[2]
    / "evidence/grok-006/candidates/shfe-ag-au-2612-2026-10-09-ag-training-dynamic-v6.json"
)
_AS_OF = RecordedAt.parse("2026-10-08T07:37:05Z")


def test_ag_training_candidate_preserves_v5_and_selects_dated_protection() -> None:
    registry = _registry()
    v5 = load_tq_dynamic_rule_release(_DAY_ONLY_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    v6 = load_tq_dynamic_rule_release(_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    assert v6.release_version == 6
    assert v6.historical_policies == (v5.policy,)
    assert v6.rules[:2] == v5.rules
    assert v6.policy_for(TradingDate.parse("2026-10-08"), _AS_OF) == v5.policy
    assert v6.policy_for(TradingDate.parse("2026-10-09"), _AS_OF) == v6.policy
    assert v6.policy_for(TradingDate.parse("2026-10-12"), _AS_OF) == v6.future_policies[0]
    for missing in ("2026-10-10", "2026-10-11", "2026-10-13"):
        with pytest.raises(ValueError, match="policy unavailable"):
            v6.policy_for(TradingDate.parse(missing), _AS_OF)

    for contract in ("SHFE.AG2612", "SHFE.AU2612"):
        instrument = registry.resolve(contract, _AS_OF).target
        for day in ("2026-10-09", "2026-10-12"):
            rule = v6.rule_for(instrument, TradingDate.parse(day), _AS_OF)
            assert rule.offset_rules.open_allowed == (contract == "SHFE.AG2612" and day == "2026-10-09")
            assert rule.offset_rules.close_allowed and rule.offset_rules.close_today_allowed
            assert rule.limits.max_open_position.amount == Decimal("1")
            assert rule.limits.max_daily_open_quantity.amount == Decimal("1")
            assert rule.limits.max_daily_close_quantity.amount == Decimal("1")
            assert rule.delivery_restrictions.new_open_forbidden_from == TradingDate.parse("2026-12-01")
            assert rule.delivery_restrictions.close_only_from == TradingDate.parse("2026-12-01")
            assert rule.last_trading_date == TradingDate.parse("2026-12-15")
            assert "training-hypothesis" in rule.provenance.source_ref
            assert not hasattr(rule, "price_limits")
            if contract == "SHFE.AG2612":
                assert rule.margin.initial_ratio.value == Decimal("0.22")
                assert rule.fees.close_today_fee.notional_rate.value == Decimal("0.00005")
            else:
                assert rule.margin.initial_ratio.value == Decimal("0.18")
                assert rule.fees.close_today_fee.per_lot.amount == Decimal("20.00")

    with pytest.raises(ValueError, match="reviewed economics or dynamic daily-limit policy unavailable"):
        v6.rule_for(registry.resolve("SHFE.AG2612", _AS_OF).target, TradingDate.parse("2026-10-13"), _AS_OF)


def test_ag_training_candidate_roll_rejects_dropped_v5_authority() -> None:
    registry = _registry()
    v5 = load_tq_dynamic_rule_release(_DAY_ONLY_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    v6 = load_tq_dynamic_rule_release(_CANDIDATE, instrument_registry=registry, as_of=_AS_OF)
    source = SimpleNamespace(symbol_contracts={"SHFE.ag2612": "SHFE.AG2612"})
    TqCaptureSource._validate_symbol_rules(source, "SHFE.ag2612", v5, v6)
    with pytest.raises(ValueError, match="dropped reviewed history"):
        TqCaptureSource._validate_symbol_rules(source, "SHFE.ag2612", v5, replace(v6, historical_policies=()))
