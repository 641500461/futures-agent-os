"""Queue event age differs from SourceFrame age; no DB, service or model call."""

from datetime import timedelta
import importlib.util
from pathlib import Path
import pytest

DEPLOY = Path("/Users/qiu/work/futures-agent-os/evidence/arch-008/2026-11-16/resumed-validation/deployment")
spec = importlib.util.spec_from_file_location("queue_guard_fixture", DEPLOY / "test_canonical_resume.py")
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)
r = f.resume
NOW = f.NOW + timedelta(minutes=2)


def queued(instrument="DCE.I2701"):
    row = f.fixture(instrument)
    for target, key in [
        (row, "recorded_at"),
        (row["content"], "snapshot_at"),
        (row["content"]["source_read_snapshot"], "cutoff"),
        (row["content"]["source_read_snapshot"], "materialized_at"),
    ]:
        target[key] = (r.stamp(target[key]) + timedelta(minutes=2)).isoformat()
    for key in ["event_time", "as_of", "available_time", "processed_at"]:
        q = row["content"]["quote_records"][0]
        q[key] = (r.stamp(q[key]) + timedelta(minutes=2)).isoformat()
    return row


@pytest.mark.parametrize("instrument", ["DCE.LH2701", "DCE.I2701"])
def test_queued_two_minutes_with_new_current_source_is_eligible(instrument):
    row = queued(instrument)
    assert (NOW - r.stamp(row["created_at"])).total_seconds() > 120
    assert r.validate_source(row, instrument, NOW)["instrument"] == instrument


def test_previous_process_created_at_still_refuses():
    row = queued()
    row["created_at"] = (r.STARTED - timedelta(microseconds=1)).isoformat()
    with pytest.raises(r.ResumeGuardError, match="OLD_PROCESS_OR_FUTURE_RUN"):
        r.validate_source(row, "DCE.I2701", NOW)


def test_future_created_at_still_refuses():
    row = queued()
    row["created_at"] = (NOW + timedelta(microseconds=1)).isoformat()
    with pytest.raises(r.ResumeGuardError, match="OLD_PROCESS_OR_FUTURE_RUN"):
        r.validate_source(row, "DCE.I2701", NOW)


def test_created_after_source_cutoff_still_refuses():
    row = queued()
    row["created_at"] = (r.stamp(row["content"]["snapshot_at"]) + timedelta(microseconds=1)).isoformat()
    with pytest.raises(r.ResumeGuardError, match="SOURCE_MATERIALIZATION_ORDER"):
        r.validate_source(row, "DCE.I2701", NOW)


def test_truly_old_product_source_still_refuses():
    with pytest.raises(r.ResumeGuardError, match="STALE_OR_FUTURE_SOURCE_TIME"):
        r.validate_source(f.fixture(), "DCE.I2701", NOW)
