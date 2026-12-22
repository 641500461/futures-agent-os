"""Ordered path checks; synthetic quotes exercise semantics, not trading edge."""

from decimal import Decimal as D
import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("holdout_paths", Path(__file__).with_name("path_audit.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
SNAP = dict(
    snapshot_at="2026-12-02T01:00:00+00:00",
    phase_start="2026-12-02T01:00:00+00:00",
    phase_end="2026-12-02T02:00:00+00:00",
    proposal_reference_inputs={"governed_simulation": {"rule_binding": {"parameters": {"tick_size": "5"}}}},
)
SETUP = dict(
    direction="LONG",
    trigger="105",
    stop="95",
    maximum_entry_price="110",
    observed_bid="100",
    observed_ask="105",
    expires_at="2026-12-02T01:05:00+00:00",
)
T = m.ns(SNAP["snapshot_at"])


def q(sec, bid, ask, id, valid=True):
    return dict(at=T + sec * 1_000_000_000, bid=D(bid), ask=D(ask), id=id, valid=valid)


@pytest.mark.parametrize(
    "bid,ask,expected",
    [
        ("95", "100", "OBSERVED_STOP_BEFORE_TRIGGER"),
        ("100", "110", "OBSERVED_SPREAD_WIDENING"),
        ("105", "110", "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT"),
        ("110", "120", "OBSERVED_GAP_BEYOND_ENTRY_LIMIT"),
    ],
)
def test_original_condition_priority(bid, ask, expected):
    assert m.terminal(SETUP, q(1, bid, ask, 2)) == expected


def test_stop_before_trigger_cannot_be_reset_at_workflow_finish():
    ticks = [q(0, "100", "105", 1), q(1, "95", "100", 2), q(2, "105", "110", 3)]
    out = m.evaluate(ticks, SETUP, SNAP, T + 3_000_000_000)
    assert out["status"] == "OBSERVED_STOP_BEFORE_TRIGGER" and out["tick_id"] == 2


@pytest.mark.parametrize(
    "ticks",
    [
        [q(0, "100", "105", 1), q(1, "105", "110", 3)],
        [q(0, "100", "105", 1), q(1, "100", "105", 2, False), q(2, "105", "110", 3)],
        [q(1, "105", "110", 2)],
    ],
)
def test_missing_or_invalid_prefix_cannot_prove_trigger(ticks):
    out = m.evaluate(ticks, SETUP, SNAP, T + 3_000_000_000)
    assert out["status"] == "INCONCLUSIVE" and not out["coverage_complete"]


def test_no_event_needs_right_sentinel_and_keeps_original_expiry():
    assert m.evaluate([q(0, "100", "105", 1)], SETUP, SNAP, T + 300_000_000_000)["status"] == "INCONCLUSIVE"
    ticks = [q(0, "100", "105", 1), q(301, "105", "110", 2)]
    out = m.evaluate(ticks, SETUP, SNAP, T + 400_000_000_000)
    assert out["status"] == "NO_TERMINAL_THROUGH_HORIZON"
    assert out["horizon"] == "2026-12-02T01:05:00+00:00"


def test_original_and_workflow_finished_results_reproduce_without_new_data():
    frozen = json.loads(m.generation.PRIVATE.read_text())
    streams, meta = m.load_sources()
    out = m.audit(frozen, streams, meta)
    assert out == m.audit(frozen, streams, meta)
    assert out["summary"]["watches"] == 39
    assert out["summary"]["original_snapshot_clock"] == {
        "OBSERVED_SPREAD_WIDENING": 11,
        "OBSERVED_STOP_BEFORE_TRIGGER": 20,
        "OBSERVED_TRIGGER_WITHIN_ENTRY_LIMIT": 4,
        "INCONCLUSIVE": 4,
    }
    assert out["summary"]["workflow_finished_feasibility"] == {
        "INVALIDATED_AT_OR_BEFORE_WORKFLOW_FINISH": 26,
        "TRIGGER_AT_OR_BEFORE_WORKFLOW_FINISH": 1,
        "AWAITING_AT_WORKFLOW_FINISH": 8,
        "INCONCLUSIVE_PATH_BEFORE_WORKFLOW_FINISH": 4,
    }
    assert out["candidate_ready"] is out["execution_authority"] is False
    assert all(not r["candidate_ready"] and not r["execution_authority"] for r in out["rows"])
