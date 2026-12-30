"""Proposal estimates use persisted exact-contract inputs, never webpage quotes."""

from copy import deepcopy
from datetime import UTC, datetime
from decimal import Decimal
import json
from pathlib import Path

import pytest

from futures_agent_os.reference_market_data.proposal_reference import (
    proposal_reference_inputs,
    validate_reference,
)
from futures_agent_os.agent_orchestration.research_model_view import research_model_view

SOURCES = Path("evidence/arch-008/2026-11-17/reference-cost-inputs/sources/records.json")


def source(instrument="DCE.LH2701"):
    return next(row for row in json.loads(SOURCES.read_text()) if row["instrument"] == instrument)


def reference(instrument="DCE.LH2701"):
    return {**source(instrument), "status": "AVAILABLE_REFERENCE", "execution_authority": False}


def quote(bid="10000", ask="10005", **extra):
    return {
        "bid_price": bid,
        "ask_price": ask,
        "as_of": "2026-11-17T06:30:00+00:00",
        "snapshot_id": "market_snapshot:test",
        **extra,
    }


def vendor_estimate(reference, quotes):
    result = proposal_reference_inputs(reference, quotes)
    return {**result, **result["vendor_baseline"]}


def test_lh_decimal_quote_fees_offset_specific_margin_and_single_spread():
    result = vendor_estimate(reference(), [quote()])
    assert result["tick_value_cny_per_lot"] == "80"
    assert result["spread_cny_per_lot"] == "80"
    long = result["one_lot_scenarios"]["LONG"]
    assert Decimal(long["notional_cny"]) == Decimal("160080")
    assert Decimal(long["reference_margin_cny"]) == Decimal("16008")
    assert Decimal(long["open_fee_cny"]) == Decimal("16.008")
    today = long["exit_scenarios"]["close_today"]
    yesterday = long["exit_scenarios"]["close_yesterday"]
    assert Decimal(today["round_trip_fees_cny"]) == Decimal("48.008")
    assert Decimal(yesterday["round_trip_fees_cny"]) == Decimal("32.008")
    assert Decimal(today["spread_plus_fees_cny_excluding_slippage"]) == Decimal("128.008")
    assert Decimal(today["break_even_price_move_excluding_slippage"]) == Decimal("8.0005")
    short = result["one_lot_scenarios"]["SHORT"]
    assert Decimal(short["open_fee_cny"]) == Decimal("16")
    assert Decimal(short["exit_scenarios"]["close_today"]["close_fee_cny"]) == Decimal("32.016")
    assert result["slippage"] == {"status": "UNKNOWN", "cny": None}
    assert result["slippage_sensitivity"]["additional_round_trip_cny_per_lot"]["1"] == "160"
    assert result["execution_authority"] is False
    assert result["reference"]["published_at"] is None
    # The site displays 9965, but arithmetic exclusively uses supplied snapshot.
    assert long["entry_price"] == "10005"


def test_i_exact_contract_fractional_tick_no_fee_rounding_or_source_price():
    result = vendor_estimate(reference("DCE.I2701"), [quote("680", "680.5")])
    assert result["tick_value_cny_per_lot"] == "50.0"
    long = result["one_lot_scenarios"]["LONG"]
    assert Decimal(long["reference_margin_cny"]) == Decimal("5444")
    assert Decimal(long["open_fee_cny"]) == Decimal("6.805")
    assert Decimal(long["exit_scenarios"]["close_today"]["spread_plus_fees_cny_excluding_slippage"]) == Decimal(
        "63.605"
    )
    assert long["exit_scenarios"]["close_today"] == long["exit_scenarios"]["close_yesterday"]


def test_fixed_per_lot_fee_and_missing_values_remain_explicit():
    ref = reference()
    ref["parameters"]["fees"]["open"] = {"basis": "CNY_PER_LOT", "value": "2.5"}
    ref["parameters"]["fees"]["close_today"] = None
    ref["parameters"]["margin_short_rate"] = None
    result = vendor_estimate(ref, [quote()])
    assert result["calculation_status"] == "PARTIAL_REFERENCE"
    assert result["missing"] == ["margin_short_rate", "fees.close_today"]
    long = result["one_lot_scenarios"]["LONG"]
    assert long["open_fee_cny"] == "2.5"
    assert long["exit_scenarios"]["close_today"]["round_trip_fees_cny"] is None
    assert Decimal(long["exit_scenarios"]["close_yesterday"]["round_trip_fees_cny"]) == Decimal("18.5")
    assert result["one_lot_scenarios"]["SHORT"]["reference_margin_cny"] is None
    assert vendor_estimate(ref, [])["calculation_status"] == "MISSING_QUOTE"
    assert vendor_estimate({"status": "MISSING"}, [quote()])["missing"] == ["persisted_contract_reference"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("tick_size", "NaN"),
        ("multiplier", "Infinity"),
        ("multiplier", "-16"),
        ("tick_size", 5.0),
        ("tick_size", True),
        ("margin_long_rate", "1.01"),
    ],
)
def test_malformed_decimal_rejected(field, value):
    payload = source()
    payload["parameters"][field] = value
    with pytest.raises(ValueError):
        validate_reference(payload)


@pytest.mark.parametrize(
    "field,value",
    [
        ("instrument", "KQ.m@DCE.lh"),
        ("instrument", "DCE.I"),
        ("decision_scope", " "),
        ("acquired_at", "2026-11-17T00:00:00"),
        ("published_at", "2099-01-01T00:00:00+00:00"),
        ("source_content_sha256", "unknown"),
    ],
)
def test_metadata_and_exact_scope_rejected(field, value):
    payload = source()
    payload[field] = value
    with pytest.raises(ValueError):
        validate_reference(payload)


def test_quote_selection_contract_and_malformed_rejected():
    result = vendor_estimate(reference(), [quote(), quote("10010", "10015", as_of="2026-11-17T06:31:00+00:00")])
    assert result["one_lot_scenarios"]["LONG"]["entry_price"] == "10015"
    for invalid in [quote("10010", "10005"), quote("NaN"), quote(instrument="DCE.I2701")]:
        with pytest.raises(ValueError):
            vendor_estimate(reference(), [invalid])


def test_capabilities_and_full_and_empty_tool_model_snapshot_preserve_inputs():
    result = vendor_estimate(reference(), [quote()])
    capabilities = result["protection_capabilities"]
    assert capabilities["protection_kind"] == "ABSOLUTE_PRICE"
    assert "mid" in capabilities["thesis_predicate_metrics"]
    assert any("guaranteed" in caveat for caveat in capabilities["risk_caveats"])
    assert any("strategy evidence" in constraint for constraint in capabilities["constraints"])
    snapshot = {"proposal_reference_inputs": result, "snapshot_at": datetime.now(UTC).isoformat()}
    before = deepcopy(snapshot)
    assert research_model_view(snapshot)["proposal_reference_inputs"] == result
    assert research_model_view({**snapshot, "research_bars": []})["proposal_reference_inputs"] == result
    assert snapshot == before


def test_governed_simulation_costs_remain_distinct_from_cheaper_vendor_reference():
    from dataclasses import replace
    from types import SimpleNamespace
    from test_market_snapshot_contracts import rule, at
    from futures_agent_os.reference_market_data import (
        Instrument,
        Variety,
        Exchange,
        ContractFee,
        FeeBasis,
        FeeSchedule,
        Rate,
        MarginRequirements,
    )
    from futures_agent_os.shared_kernel import Price, Quantity
    from futures_agent_os.reference_market_data.proposal_reference import simulation_rule_inputs

    # A labelled typed fixture models the governed pilot's conservative economics.
    fee = ContractFee(FeeBasis.NOTIONAL_RATE, notional_rate=Rate("0.00020", 5))
    governed_rule = replace(
        rule(),
        instrument=Instrument(Variety(Exchange.DCE, "LH", "test pig"), "2701"),
        multiplier=Quantity("16", "tonne/lot", 0),
        tick_size=Price("5", "CNY", "CNY/tonne", 0),
        margin=MarginRequirements(Rate("0.15", 2), Rate("0.15", 2)),
        fees=FeeSchedule(fee, fee, fee),
    )
    snapshot = SimpleNamespace(
        rule_resolution=SimpleNamespace(rule=governed_rule),
        snapshot_id="snapshot:typed-fixture",
        expected_content_sha256="a" * 64,
        as_of=at(14),
    )
    bound = simulation_rule_inputs(snapshot)
    quoted = quote(snapshot_sha256="a" * 64)
    result = proposal_reference_inputs(reference(), [quoted], bound)
    vendor = result["vendor_baseline"]["one_lot_scenarios"]["LONG"]
    actual = result["governed_simulation"]["one_lot_scenarios"]["LONG"]
    assert Decimal(vendor["reference_margin_cny"]) == Decimal("16008")
    assert Decimal(actual["reference_margin_cny"]) == Decimal("24012")
    assert Decimal(actual["open_fee_cny"]) == Decimal("32.016")
    assert Decimal(actual["exit_scenarios"]["close_yesterday"]["round_trip_fees_cny"]) == Decimal("64.016")
    assert Decimal(actual["exit_scenarios"]["close_today"]["spread_plus_fees_cny_excluding_slippage"]) == Decimal(
        "144.016"
    )
    assert bound["rule"]["provenance"]["source_ref"] == governed_rule.provenance.source_ref
    assert result["governed_simulation"]["rule_binding"]["rule_version"] == governed_rule.version
    assert "governed_simulation" in result["primary_cost_basis"]
    assert "spread is already" in result["pnl_accounting"]
    assert result["slippage"]["cny"] is None
    assert "not stop/target recommendations" in result["scenario_scope"]
    unchanged = deepcopy(bound)
    missing_ref = {"status": "MISSING", "instrument": "DCE.LH2701"}
    assert (
        proposal_reference_inputs(missing_ref, [quoted], bound)["governed_simulation"]["calculation_status"]
        == "AVAILABLE_REFERENCE_ESTIMATE"
    )
    assert bound == unchanged
    with pytest.raises(ValueError, match="BINDING_MISMATCH"):
        proposal_reference_inputs(reference(), [quote(snapshot_sha256="b" * 64)], bound)
    with pytest.raises(ValueError, match="CONTRACT_MISMATCH"):
        proposal_reference_inputs(reference("DCE.I2701"), [quoted], bound)


def test_third_contract_reference_uses_exact_identity_and_scope_without_pilot_allowlist():
    payload = {**source(), "instrument": "SHFE.CU2703", "decision_scope": "configured-copper-simulation"}
    assert validate_reference(payload) == payload
    result = proposal_reference_inputs({**payload, "status": "AVAILABLE_REFERENCE"}, [quote(instrument="SHFE.CU2703")])
    assert result["vendor_baseline"]["calculation_status"] == "AVAILABLE_REFERENCE_ESTIMATE"
    assert result["execution_authority"] is False
