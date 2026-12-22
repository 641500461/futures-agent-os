from copy import deepcopy
import json

import pytest

from futures_agent_os.agent_orchestration.simulation_review_facts import simulation_review_facts
from futures_agent_os.reference_market_data.proposal_reference import protection_capabilities


def snapshot():
    common = {
        "owner": "deterministic_domain",
        "schema_version": "owner-research-snapshot-v1",
        "source_ref": "owner:synthetic",
        "account_id": "account-synthetic",
        "decision_scope": "main-lh-i-simulation",
        "as_of": "2026-12-15T00:00:00Z",
        "available_at": "2026-12-15T00:00:00Z",
    }
    return {
        "instrument": "DCE.C2701",
        "account_id": "account-synthetic",
        "decision_scope": "main-lh-i-simulation",
        "snapshot_at": "2026-12-15T00:00:00Z",
        "owner_facts_status": "AVAILABLE",
        "owner_facts_missing": [],
        "portfolio_facts": {
            **common,
            "positions": [
                {
                    "instrument": "DCE.C2701",
                    "direction": "LONG",
                    "quantity": "2",
                    "average_price": "PRIVATE_ENTRY",
                    "stop_price": "PRIVATE_STOP",
                    "margin": "PRIVATE_MARGIN",
                }
            ],
            "pending_orders": [
                {
                    "instrument": "SHFE.AU2702",
                    "direction": "SHORT",
                    "quantity": "3",
                    "filled_quantity": "1",
                    "price": "PRIVATE_ORDER",
                }
            ],
        },
        "risk_facts": {**common, "available_risk": "100", "reserved_risk": "0", "limits": {"max_quantity": "3"}},
        "proposal_reference_inputs": {
            "protection_capabilities": protection_capabilities(),
            "governed_simulation": {"rule_binding": {"parameters": {"tick_size": "2", "multiplier": "5"}}},
        },
    }


def test_private_fields_immutability_and_gross_direction_exposure():
    s = snapshot()
    original = deepcopy(s)
    result = simulation_review_facts(s)
    assert s == original
    assert "PRIVATE" not in json.dumps(result)
    assert result["owner_facts_status"] == "AVAILABLE"
    assert result["account_exposure"]["position_count"] == 1
    assert result["account_exposure"]["pending_remaining_by_instrument_direction"] == [
        {"instrument": "SHFE.AU2702", "direction": "SHORT", "quantity_lots": "2"}
    ]
    assert result["cost_scenarios"]["additional_round_trip_cny_per_lot"] == {"1": "20", "2": "40", "3": "60"}
    assert result["protection"]["snapshot_capability_matches_source"] is True
    assert result["protection"]["guaranteed_fill"] is False
    assert "NOT_EXECUTABLE_AS_PROPOSED" in result["entry_execution"]["conditional_proposal"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("account_id", "other"),
        ("decision_scope", "other"),
        ("as_of", "2026-12-14T00:00:00Z"),
        ("as_of", "bad"),
        ("available_at", "2026-12-16T00:00:00Z"),
        ("as_of", "2026-12-15T00:00:00"),
    ],
)
def test_foreign_or_stale_owner_never_flat(field, value):
    s = snapshot()
    s["portfolio_facts"][field] = value
    result = simulation_review_facts(s)
    assert result["owner_facts_status"] == "UNKNOWN"
    assert result["account_exposure"]["position_count"] is None


@pytest.mark.parametrize(
    "bad", [None, [], {}, "PRIVATE_LABEL", True, "NaN", "Infinity", "1e999999999", "-1", "1e-999999999"]
)
def test_bad_values_fail_unknown_without_exception(bad):
    s = snapshot()
    s["portfolio_facts"]["positions"][0]["quantity"] = bad
    s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"] = bad
    s["owner_facts_missing"] = [bad]
    result = simulation_review_facts(s)
    assert result["account_exposure"]["position_count"] is None
    assert result["cost_scenarios"]["additional_round_trip_cny_per_lot"] == {}
    assert "PRIVATE_LABEL" not in json.dumps(result)


@pytest.mark.parametrize("field", ["instrument", "direction"])
def test_untrusted_labels_do_not_escape(field):
    s = snapshot()
    s["portfolio_facts"]["positions"][0][field] = "PRIVATE_LABEL"
    assert "PRIVATE_LABEL" not in json.dumps(simulation_review_facts(s))


def test_partial_and_absent_have_distinct_semantics():
    s = snapshot()
    s["owner_facts_status"] = "PARTIAL"
    s["risk_facts"] = {}
    assert simulation_review_facts(s)["owner_facts_status"] == "PARTIAL"
    assert simulation_review_facts(s)["risk_capacity_cny"]["available_risk"] is None
    assert simulation_review_facts({})["account_exposure"]["position_count"] is None
    s["portfolio_facts"]["positions"] = []
    s["portfolio_facts"]["pending_orders"] = []
    assert simulation_review_facts(s)["account_exposure"]["position_count"] == 0


def test_invalid_capability_not_trusted_or_forwarded():
    s = snapshot()
    s["proposal_reference_inputs"]["protection_capabilities"] = {"source_ref": "PRIVATE_LABEL"}
    result = simulation_review_facts(s)
    assert result["protection"]["snapshot_capability_matches_source"] is False
    assert "PRIVATE_LABEL" not in json.dumps(result)


@pytest.mark.parametrize(
    "field",
    [
        "portfolio_facts",
        "risk_facts",
        "proposal_reference_inputs",
        "owner_facts_status",
        "owner_facts_missing",
        "instrument",
        "snapshot_at",
    ],
)
@pytest.mark.parametrize("value", [None, [], {}, True, "PRIVATE_LABEL"])
def test_malformed_envelopes_do_not_throw_or_forward_labels(field, value):
    s = snapshot()
    s[field] = value
    result = simulation_review_facts(s)
    assert "PRIVATE_LABEL" not in json.dumps(result)


def test_pending_overfill_unknown_and_long_short_not_netted():
    s = snapshot()
    s["portfolio_facts"]["pending_orders"][0]["filled_quantity"] = "4"
    result = simulation_review_facts(s)
    assert result["account_exposure"]["pending_order_count"] is None
    s = snapshot()
    s["portfolio_facts"]["positions"].append({"instrument": "DCE.C2701", "direction": "SHORT", "quantity": "2"})
    result = simulation_review_facts(s)
    assert len(result["account_exposure"]["positions_by_instrument_direction"]) == 2
