"""No provider, trading or database calls. Test the post-interruption evidence checks."""

from datetime import timedelta
import json
from types import SimpleNamespace
from uuid import UUID

import pytest
from recovery_inputs import DAY, NIGHT, summarize


def interrupted():
    records = []
    for i in range(111):
        key = str(UUID(int=i % 107 + 1))
        records.append(
            SimpleNamespace(
                key=key,
                status="DEFERRED",
                request_key=f"{i + 1:064x}",
                trace_key=f"{i + 301:064x}",
                payload=json.dumps({"parent_run_id": key}),
            )
        )
    return records


def current(payload, *, ready="false", state=None, issue=None):
    key = str(UUID(int=222))
    snap = SimpleNamespace(key=key, learning=[], reviews=[], cutoff=DAY, state=state, ready=ready)
    call = SimpleNamespace(
        key=key,
        status="COMPLETED",
        provider="completed",
        payload=json.dumps(
            {"parent_run_id": key, "snapshot": {"snapshot_at": DAY.isoformat()}, "learning_inputs": [], **payload}
        ),
        recorded_at=DAY + timedelta(seconds=1),
        issue=issue,
    )
    return snap, call


def test_clean_call_has_no_reference_even_with_common_zero_prefix():
    s, t = current({})
    a = summarize(interrupted(), [s], [t], DAY)
    assert a["workflows_with_literal_prior_reference"] == 0 and a["role_checks"]["literal_prior_reference"] == 0
    assert a["role_checks"]["current_snapshot_time"] == a["role_checks"]["parent_matches_current"] == 1
    assert a["role_learning_inputs"] == {"empty": 1}


@pytest.mark.parametrize("field", ["key", "request_key", "trace_key"])
def test_nested_match_identifies_one_workflow_and_two_calls(field):
    old = interrupted()
    s, t = current({"upstream": [{"ref": "test:" + getattr(old[-1], field) + ":suffix"}]})
    a = summarize(old, [s], [t, t], DAY)
    assert a["workflows_with_literal_prior_reference"] == 1 and a["role_checks"]["literal_prior_reference"] == 2


def test_missing_and_mismatched_data_are_visible():
    s, t = current(
        {"parent_run_id": "other", "snapshot": {"snapshot_at": NIGHT.isoformat()}, "learning_inputs": None},
        ready="true",
        state="NOT_EVALUATED",
        issue="LOCAL_TIMEOUT",
    )
    s.reviews = [{"recorded_at": NIGHT.isoformat()}, {}]
    s.learning = None
    a = summarize(interrupted(), [s], [t], DAY)
    assert a["role_checks"]["current_snapshot_time"] == a["role_checks"]["parent_matches_current"] == 0
    assert a["role_checks"]["snapshot_time_missing_or_different"] == 1
    assert a["role_learning_inputs"] == a["snapshot_learning"] == {"not_present": 1}
    assert a["entries_recorded_since_outage_start"] == a["trade_review_entries_undated"] == 1
    assert a["workflows_with_availability_flag"] == a["not_evaluated_yet_ready"] == 1
