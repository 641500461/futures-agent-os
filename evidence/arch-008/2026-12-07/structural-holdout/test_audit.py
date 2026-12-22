"""Frozen generation audit checks; no provider or database calls."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("structural_holdout_audit", Path(__file__).with_name("audit.py"))
m = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)
FROZEN = json.loads(m.PRIVATE.read_text())


def test_replay_preserves_all_rows_and_both_directional_branches():
    result = m.audit(FROZEN)
    assert result == m.audit(copy.deepcopy(FROZEN))
    assert len(result["rows"]) == len(FROZEN["runs"]) == 73
    assert {r["run_id"] for r in result["rows"]} == {r["run_id"] for r in FROZEN["runs"]}
    assert all(not r["setups"] or {s["direction"] for s in r["setups"]} == {"LONG", "SHORT"} for r in result["rows"])
    assert result["summary"]["setup_status_counts"] == {"CONDITIONAL_WATCH": 39, "REJECTED": 29}
    assert result["candidate_ready"] is result["execution_authority"] is False


def test_missing_original_assessment_is_retained_without_upgrade():
    result = m.audit(FROZEN)
    missing = [r for r in result["rows"] if r["data_status"] is None]
    assert len(missing) == 19
    assert all(r["skipped"] == "NO_ORIGINAL_DATA_ASSESSMENT" and not r["setups"] for r in missing)


def test_model_decisions_and_future_outcome_text_do_not_change_generation():
    changed = copy.deepcopy(FROZEN)
    for r in changed["runs"]:
        if r["result"]:
            r["result"]["decision"] = "CANDIDATE"
            r["result"]["traces"] = {"future": {"profit": "999999", "next_quote": "999999"}}
    assert m.audit(changed) == m.audit(FROZEN)


@pytest.mark.parametrize("field,value", [("generation", 26), ("instrument", "DCE.I2701"), ("decision_scope", "other")])
def test_other_generation_instrument_and_scope_are_rejected(field, value):
    changed = copy.deepcopy(FROZEN)
    changed[field] = value
    with pytest.raises(AssertionError):
        m.audit(changed)


def test_changed_frozen_snapshot_is_rejected():
    changed = copy.deepcopy(FROZEN)
    row = next(r for r in changed["runs"] if r["snapshot"] and (r.get("result") or {}).get("strategy_data_assessment"))
    row["snapshot"]["snapshot_at"] = "2099-01-01T00:00:00+00:00"
    with pytest.raises(AssertionError):
        m.audit(changed)
