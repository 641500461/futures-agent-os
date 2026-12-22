"""Isolated proposal evidence contract; all quotes are synthetic."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import pytest

from futures_agent_os.agent_orchestration.simulation_window_evidence import simulation_window_evidence as evidence


def snapshot(n=4):
    base = datetime(2026, 12, 15, 1, 0, tzinfo=timezone.utc)
    rows = []
    for i in range(n):
        event = base + timedelta(minutes=i, seconds=10)
        receipt = event + timedelta(seconds=1)
        rows.append(
            dict(
                event_time=event.isoformat(),
                available_time=receipt.isoformat(),
                as_of=receipt.isoformat(),
                sample_minute=receipt.replace(second=0).isoformat(),
                bid_price=str(100 + i),
                ask_price=str(101 + i),
                bid_size="4",
                ask_size="1",
                source_ref="synthetic",
                snapshot_sha256=str(i),
                observation_sha256=str(i),
            )
        )
    cutoff = (base + timedelta(minutes=n - 1, seconds=12)).isoformat()
    return dict(
        snapshot_at=cutoff,
        instrument="DCE.C2701",
        source="qualified_ram_q4_bid_ask_quotes",
        trading_date="2026-12-15",
        session="synthetic-day",
        phase_start=base.isoformat(),
        phase_end=(base + timedelta(hours=1)).isoformat(),
        research_quote_window=dict(
            schema_version="arch008-live-quote-window/1",
            is_trade_bar=False,
            requested_cutoff=cutoff,
            instrument="DCE.C2701",
            trading_date="2026-12-15",
            session="synthetic-day",
            records=rows,
        ),
        proposal_reference_inputs={"governed_simulation": {"rule_binding": {"parameters": {"tick_size": "1"}}}},
    )


def test_valid_is_pure_compact_non_authoritative():
    s = snapshot()
    before = deepcopy(s)
    out = evidence(s)
    assert s == before
    assert out["window_status"] == "VALID_LATEST_WINDOW"
    assert out["latest_pair_status"] == "QUALIFIED_LATEST"
    assert out["sample_count"] == 4
    assert out["statistics"]["both_sides_one_lot_samples"] == 4
    assert out["statistics"]["bid_larger_samples"] == 4
    assert out["statistics"]["book_side_switch_count"] == 0
    assert out["statistics"]["midpoint_range_ticks"] == "3.0"
    assert out["execution_authority"] is False
    rendered = json.dumps(out)
    for raw in ["2026-", "bid_price", "ask_price", "source_ref", "observation_sha256", "records"]:
        assert raw not in rendered


@pytest.mark.parametrize(
    "field,value",
    [
        ("event_time", "2099-01-01T00:00:00+00:00"),
        ("available_time", "2099-01-01T00:00:00+00:00"),
        ("bid_price", "NaN"),
        ("ask_price", "-1"),
        ("bid_size", "Infinity"),
        ("sample_minute", "2026-12-15T00:55:00+00:00"),
        ("source_ref", ""),
    ],
)
def test_invalid_earlier_row_never_hidden_by_good_latest_pair(field, value):
    s = snapshot()
    s["research_quote_window"]["records"][0][field] = value
    out = evidence(s)
    assert out["window_status"] == "INVALID_OR_INCOMPLETE_WINDOW"
    assert "statistics" not in out


def test_gap_duplicate_out_of_order_and_session():
    for change in ["gap", "duplicate", "reverse", "session"]:
        s = snapshot()
        rows = s["research_quote_window"]["records"]
        if change == "gap":
            rows.pop(1)
        elif change == "duplicate":
            rows[0]["observation_sha256"] = rows[1]["observation_sha256"]
        elif change == "reverse":
            rows.reverse()
        else:
            s["research_quote_window"]["session"] = "wrong"
        assert "statistics" not in evidence(s)


def test_stale_never_aggregates():
    s = snapshot()
    cutoff = "2026-12-15T01:09:00+00:00"
    s["snapshot_at"] = s["research_quote_window"]["requested_cutoff"] = cutoff
    assert "statistics" not in evidence(s)


def test_rollover_is_not_latest_and_no_window_stats():
    s = snapshot(3)
    row = s["research_quote_window"]["records"][-1]
    row.update(
        event_time="2026-12-15T01:01:59+00:00",
        as_of="2026-12-15T01:02:00+00:00",
        available_time="2026-12-15T01:02:00+00:00",
    )
    out = evidence(s)
    assert out["latest_pair_status"] == "UNQUALIFIED_LATEST"
    assert out["rollover_previous_pair_status"] == "QUALIFIED_PREVIOUS_NOT_LATEST"
    assert "statistics" not in out


@pytest.mark.parametrize("n", [0, 1, 2])
def test_small_sample_does_not_assert_persistence(n):
    out = evidence(snapshot(n))
    assert "statistics" not in out
    assert out["persistence_status"] == "INSUFFICIENT_SAMPLES"


def test_pressure_switch_and_adverse_jump_are_symmetric_descriptions():
    s = snapshot()
    rows = s["research_quote_window"]["records"]
    rows[1].update(bid_size="1", ask_size="3", bid_price="98", ask_price="101")
    rows[2].update(bid_size="0", ask_size="0")
    stats = evidence(s)["statistics"]
    assert stats["both_sides_one_lot_samples"] == 3
    assert stats["book_side_switch_count"] == 1
    assert stats["max_sampled_bid_down_ticks"] == "2"
    assert stats["max_sampled_ask_up_ticks"] == "2"
    assert stats["max_spread_ticks"] == "3"


def test_missing_bad_tick_keeps_time_evidence_only():
    for tick in ["0", "NaN", None]:
        s = snapshot()
        s["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]["tick_size"] = tick
        out = evidence(s)
        assert out["window_status"] == "VALID_LATEST_WINDOW"
        assert "statistics" not in out


def test_bad_shapes_fail_closed():
    for s in [None, {}, {"research_quote_window": None}, {"research_quote_window": {"records": [None]}}]:
        assert "statistics" not in evidence(s)


def test_duplicate_terminal_rollover_cannot_bypass_validation():
    s = snapshot(3)
    row = s["research_quote_window"]["records"][-1]
    row["event_time"] = s["research_quote_window"]["records"][-2]["event_time"]
    out = evidence(s)
    assert out["terminal_rollover_observed"] is True
    assert out["latest_pair_status"] == "UNQUALIFIED_LATEST"
    assert out["rollover_previous_pair_status"] == "NOT_ESTABLISHED"
    assert "statistics" not in out


def test_window_statistics_are_price_translation_invariant():
    s = snapshot()
    shifted = deepcopy(s)
    for row in shifted["research_quote_window"]["records"]:
        for key in ("bid_price", "ask_price"):
            row[key] = str(int(row[key]) + 900000)
    assert evidence(s) == evidence(shifted)


def test_no_earlier_qualified_pair_used_after_latest_wrong_session_or_future():
    s = snapshot()
    s["research_quote_window"]["records"][-1]["available_time"] = "2099-01-01T00:00:00+00:00"
    out = evidence(s)
    assert out["latest_pair_status"] == "UNQUALIFIED_LATEST"
    assert out["rollover_previous_pair_status"] == "NOT_ESTABLISHED"
    assert "statistics" not in out


def test_disclosure_limit_and_integer_age_and_bucket_span():
    out = evidence(snapshot())
    assert type(out["latest_sample_age_seconds"]) is int
    assert out["observed_minute_bucket_span_seconds"] == 180
    out = evidence(snapshot(17))
    assert "statistics" not in out
    assert out["persistence_status"] == "WINDOW_EXCEEDS_REPORTING_LIMIT"
    out = evidence(snapshot(1))
    assert out["window_status"] == "INSUFFICIENT_SAMPLES"
    assert out["latest_pair_status"] == "UNQUALIFIED_LATEST"
