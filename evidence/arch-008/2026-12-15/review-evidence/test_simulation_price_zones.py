from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import pytest
from simulation_price_zones import simulation_price_zones


def fixture(position=2, tick="1", spread=1, n=6):
    tick = Decimal(tick)
    base = datetime(2026, 12, 15, 1, tzinfo=timezone.utc)
    offsets = [-3, 2, -2, 1, -1, 0]
    rows = []
    for i in range(n):
        at = base + timedelta(minutes=i, seconds=10)
        bid = Decimal(100 + position + (offsets[i] if i < 6 else 0)) * tick
        rows.append(
            dict(
                snapshot_id=str(i),
                snapshot_sha256="snapshot" + str(i),
                observation_sha256="observation" + str(i),
                source_ref="synthetic",
                event_time=at.isoformat(),
                available_time=at.isoformat(),
                as_of=at.isoformat(),
                sample_minute=at.replace(second=0).isoformat(),
                bid_price=str(bid),
                ask_price=str(bid + spread * tick),
                bid_size="2",
                ask_size="3",
            )
        )
    cutoff = (base + timedelta(minutes=n - 1, seconds=12)).isoformat()
    return dict(
        snapshot_at=cutoff,
        instrument="DCE.C2701",
        source="qualified_ram_q4_bid_ask_quotes",
        trading_date="2026-12-15",
        session="fixture",
        phase_start=base.isoformat(),
        phase_end=(base + timedelta(hours=1)).isoformat(),
        quote_records=[deepcopy(rows[-1])],
        research_quote_window=dict(
            schema_version="arch008-live-quote-window/1",
            is_trade_bar=False,
            requested_cutoff=cutoff,
            instrument="DCE.C2701",
            trading_date="2026-12-15",
            session="fixture",
            records=rows,
        ),
        proposal_reference_inputs={"governed_simulation": {"rule_binding": {"parameters": {"tick_size": str(tick)}}}},
    )


def test_pure_non_authoritative_closed_zones():
    s = fixture()
    before = deepcopy(s)
    out = simulation_price_zones(s)
    assert s == before
    assert out["status"] == "DESCRIPTIVE_INTERVALS_ONLY"
    assert out["current_bid_zone"] == ["100", "109"]
    assert out["current_ask_zone"] == ["101", "110"]
    assert out["prior_bid_low_zone"] == ["97", "106"]
    assert out["prior_bid_high_zone"] == ["102", "111"]
    assert out["execution_authority"] is False
    text = json.dumps(out)
    for forbidden in ["2026-", "synthetic", "sha256", "bid_price", "event_time", "bid_size"]:
        assert forbidden not in text


@pytest.mark.parametrize("spread", [0, 1, 2, 3, 12, 21])
@pytest.mark.parametrize("tick", ["1", "0.2", "0.25", "0.001"])
def test_same_anchor_same_offsets_has_same_output_for_all_ten_positions(spread, tick):
    # B=100+ceil(-spread/2)+position keeps midpoint in anchor bucket 100.
    start = -(spread // 2)
    outputs = [simulation_price_zones(fixture(position=start + i, tick=tick, spread=spread)) for i in range(10)]
    assert all(out == outputs[0] for out in outputs)
    assert outputs[0]["status"] == "DESCRIPTIVE_INTERVALS_ONLY"
    for key in [
        "current_bid_zone",
        "current_ask_zone",
        "prior_bid_low_zone",
        "prior_bid_high_zone",
        "prior_ask_low_zone",
        "prior_ask_high_zone",
    ]:
        lo, hi = map(Decimal, outputs[0][key])
        assert (hi - lo) / Decimal(tick) == 9


@pytest.mark.parametrize(
    "kind",
    [
        "future",
        "gap",
        "too_few",
        "too_many",
        "wrong_session",
        "wrong_current_id",
        "wrong_current_price",
        "wrong_current_depth",
        "off_tick",
        "negative",
        "nan",
        "tick_nan",
        "missing_current",
    ],
)
def test_fail_closed(kind):
    s = fixture()
    rows = s["research_quote_window"]["records"]
    if kind == "future":
        rows[0]["available_time"] = "2099-01-01T00:00:00+00:00"
    elif kind == "gap":
        rows.pop(1)
    elif kind == "too_few":
        s = fixture(n=5)
    elif kind == "too_many":
        s = fixture(n=17)
    elif kind == "wrong_session":
        s["research_quote_window"]["session"] = "other"
    elif kind == "wrong_current_id":
        s["quote_records"][0]["observation_sha256"] = "other"
    elif kind == "wrong_current_price":
        s["quote_records"][0]["bid_price"] = "103"
    elif kind == "wrong_current_depth":
        s["quote_records"][0]["bid_size"] = "20"
    elif kind == "off_tick":
        rows[0]["bid_price"] = "99.5"
    elif kind == "negative":
        rows[0]["ask_price"] = "-1"
    elif kind == "nan":
        rows[0]["bid_price"] = "NaN"
    elif kind == "tick_nan":
        s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"] = "NaN"
    elif kind == "missing_current":
        s["quote_records"] = []
    out = simulation_price_zones(s)
    assert out["status"] == "UNAVAILABLE"
    assert not any(key.endswith("_zone") for key in out)


def test_earlier_spreads_use_same_side_offsets_not_midpoint_offsets():
    s = fixture()
    s["research_quote_window"]["records"][1]["ask_price"] = "110"
    out = simulation_price_zones(s)
    assert out["prior_bid_high_zone"] == ["102", "111"]
    assert out["prior_ask_high_zone"] == ["108", "117"]


def test_current_extreme_is_excluded_from_prior_window():
    s = fixture()
    for row in s["research_quote_window"]["records"][:-1]:
        row["bid_price"] = str(Decimal(row["bid_price"]) - 10)
        row["ask_price"] = str(Decimal(row["ask_price"]) - 10)
    out = simulation_price_zones(s)
    assert out["prior_bid_high_zone"] == ["92", "101"]


@pytest.mark.parametrize(
    "field", ["snapshot_id", "snapshot_sha256", "source_ref", "event_time", "available_time", "as_of"]
)
def test_each_current_identity_field_must_match(field):
    s = fixture()
    s["quote_records"][0][field] = "other"
    assert simulation_price_zones(s)["status"] == "UNAVAILABLE"


def test_bad_shapes_return_no_partial_zones():
    for value in [None, {}, {"quote_records": None}, {"research_quote_window": None}]:
        assert simulation_price_zones(value) == {"status": "UNAVAILABLE", "execution_authority": False}


def test_large_off_grid_value_is_not_rounded_into_an_integer_tick():
    s = fixture()
    s["research_quote_window"]["records"][0]["bid_price"] = "100000000000000000000000000000.5"
    s["research_quote_window"]["records"][0]["ask_price"] = "100000000000000000000000000002"
    assert simulation_price_zones(s)["status"] == "UNAVAILABLE"
