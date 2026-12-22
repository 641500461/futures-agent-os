import pytest
from decimal import Decimal as D
from price_granularity import geometry

ECON = {
    "tick_size": "1",
    "multiplier": "10",
    "fees": {"open": {"basis": "CNY_PER_LOT", "value": "2.5"}, "close_today": {"basis": "CNY_PER_LOT", "value": "2.5"}},
}


def example(lo="100", high="111"):
    return dict(
        status="DESCRIPTIVE_INTERVALS_ONLY",
        execution_authority=False,
        current_bid_zone=[lo, str(D(lo) + 9)],
        current_ask_zone=[str(D(lo) + 1), str(D(lo) + 10)],
        prior_bid_high_zone=[high, str(D(high) + 9)],
        prior_ask_low_zone=["90", "99"],
    )


def test_decrease_by_nine_ticks_for_fixed_reference_across_ten_levels():
    item = geometry(example(), ECON, 1)
    assert item["aligned_distance_ticks"] == 10
    assert item["fixed_distance_ticks"] == 1
    assert item["aligned_covers"] and item["fixed_covers"] and item["aligned_stress"]
    assert not item["fixed_stress"]
    assert item == geometry(example(), ECON, -1)


def test_tight_headroom_vanishes_without_claim_of_required_coverage():
    item = geometry(example(high="106"), ECON, 1)
    assert item["aligned_covers"] and item["aligned_stress"]
    assert not item["fixed_covers"] and not item["fixed_stress"]


def test_notional_fees_max_across_all_anchors():
    econ = {
        **ECON,
        "fees": {
            "open": {"basis": "NOTIONAL_RATE", "value": "0.0095"},
            "close_today": {"basis": "CNY_PER_LOT", "value": "0"},
        },
    }
    assert not geometry(example(high="102"), econ, 1)["aligned_covers"]
    assert geometry(example(high="103"), econ, 1)["aligned_covers"]
    assert not geometry(example(high="103"), econ, 1)["aligned_stress"]


def test_reject_invalid_tick_or_scope():
    with pytest.raises(ValueError):
        geometry(dict(example(), execution_authority=True), ECON, 1)
    with pytest.raises(ValueError):
        geometry(dict(example(), current_ask_zone=["100", "108"]), ECON, 1)
    with pytest.raises(ValueError):
        geometry(example(), ECON, 0)


def test_negative_displayed_distance_and_breakeven():
    c = geometry(example(high="98"), ECON, 1)
    assert c["aligned_distance_ticks"] == -3 and not c["aligned_covers"]
    econ = {
        **ECON,
        "fees": {"open": {"basis": "CNY_PER_LOT", "value": "5"}, "close_today": {"basis": "CNY_PER_LOT", "value": "5"}},
    }
    assert not geometry(example(high="102"), econ, 1)["aligned_covers"]
