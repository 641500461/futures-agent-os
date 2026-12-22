"""Offline guard regressions using actual retained schema with SYNTHETIC times.

No fixture proves fresh live data, readiness or permission to resume.
"""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("arch008_canonical_resume", HERE / "canonical_resume.py")
resume = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resume)
NOW = datetime(2026, 11, 16, 5, 30, 10, tzinfo=UTC)
RAW = next((HERE.parent / "pre-install-natural-readback/runs").rglob("*.json"))


def fixture(instrument="DCE.I2701"):
    raw = json.loads(RAW.read_text())
    artifact = next(a for a in raw["artifacts"] if a["kind"] == "SNAPSHOT")
    row = {
        **deepcopy(artifact),
        **{k: deepcopy(raw[k]) for k in ("created_at", "run_id", "trigger_origin", "trigger_payload", "claim")},
    }
    for obj in (row["trigger_payload"], row["content"]):
        obj.update(
            instrument=instrument, phase_start=resume.MANIFEST["phase_start"], phase_end=resume.MANIFEST["phase_end"]
        )
    row["created_at"] = "2026-11-16T05:30:01+00:00"
    row["recorded_at"] = "2026-11-16T05:30:03.100000+00:00"
    row["content"]["snapshot_at"] = "2026-11-16T05:30:03+00:00"
    row["content"]["source_read_snapshot"].update(
        cutoff="2026-11-16T05:30:03+00:00", materialized_at="2026-11-16T05:30:03.050000+00:00"
    )
    row["content"]["quote_records"] = [row["content"]["quote_records"][0]]
    quote = row["content"]["quote_records"][0]
    for key in ("as_of", "available_time", "processed_at"):
        quote[key] = "2026-11-16T05:30:02.600000+00:00"
    quote["event_time"] = "2026-11-16T05:30:02.500000+00:00"
    return row


def test_actual_schema_with_synthetic_afternoon_times_is_accepted():
    rows = [fixture(i) for i in resume.INSTRUMENTS]
    result = resume.validate_pair(rows, NOW)
    assert {item["instrument"] for item in result} == set(resume.INSTRUMENTS)


@pytest.mark.parametrize("shift", [timedelta(seconds=31), timedelta(seconds=-31)])
@pytest.mark.parametrize(
    "field",
    [
        "recorded_at",
        "snapshot_at",
        "cutoff",
        "materialized_at",
        "event_time",
        "as_of",
        "available_time",
        "processed_at",
    ],
)
def test_each_required_timestamp_rejects_stale_or_future(field, shift):
    row = fixture()
    target = (
        row
        if field in {"created_at", "recorded_at"}
        else row["content"]
        if field == "snapshot_at"
        else row["content"]["source_read_snapshot"]
        if field in {"cutoff", "materialized_at"}
        else row["content"]["quote_records"][0]
    )
    target[field] = (NOW - shift).isoformat()
    with pytest.raises(resume.ResumeGuardError):
        resume.validate_source(row, "DCE.I2701", NOW)


@pytest.mark.parametrize("origin", ["ACCOUNT", "SYSTEM"])
def test_maintenance_cannot_substitute_for_product_market_source(origin):
    row = fixture()
    row["trigger_origin"] = origin
    with pytest.raises(resume.ResumeGuardError, match="MAINTENANCE"):
        resume.validate_source(row, "DCE.I2701", NOW)


@pytest.mark.parametrize("where", ["trigger_payload", "content", "claim"])
def test_wrong_scope_rejected_in_trigger_source_and_producer(where):
    row = fixture()
    row[where]["decision_scope"] = "different-scope"
    with pytest.raises(resume.ResumeGuardError):
        resume.validate_source(row, "DCE.I2701", NOW)


def test_one_fresh_contract_cannot_resume_both():
    with pytest.raises(resume.ResumeGuardError, match="BOTH_EXACT"):
        resume.validate_pair([fixture()], NOW)


def test_unmodified_retained_morning_snapshot_cannot_be_reused():
    raw = json.loads(RAW.read_text())
    artifact = next(a for a in raw["artifacts"] if a["kind"] == "SNAPSHOT")
    row = {**artifact, **{k: raw[k] for k in ("created_at", "run_id", "trigger_origin", "trigger_payload", "claim")}}
    with pytest.raises(resume.ResumeGuardError):
        resume.validate_source(row, raw["trigger_payload"]["instrument"], NOW)


@pytest.mark.parametrize(
    "mutation",
    [
        "expired",
        "quality",
        "source",
        "producer_generation",
        "instrument",
        "trading_date",
        "calendar",
        "crossed_book",
        "zero_size",
        "nan_price",
    ],
)
def test_qualified_source_shape_and_actual_identity_cannot_be_waived(mutation):
    row = fixture()
    source = row["content"]
    if mutation == "expired":
        source["expired"] = True
    elif mutation == "quality":
        source["quality_level"] = "Q2"
    elif mutation == "source":
        source["source"] = "independent_probe"
    elif mutation == "producer_generation":
        row["claim"]["generation"] = 4
    elif mutation == "instrument":
        source["instrument"] = "DCE.I2705"
    elif mutation == "trading_date":
        source["trading_date"] = "2026-11-13"
    elif mutation == "calendar":
        source["calendar_assumption"] = "weekday_guess"
    elif mutation == "crossed_book":
        source["quote_records"][0].update(bid_price="999", ask_price="1")
    elif mutation == "zero_size":
        source["quote_records"][0]["bid_size"] = "0"
    elif mutation == "nan_price":
        source["quote_records"][0]["bid_price"] = "NaN"
    with pytest.raises(resume.ResumeGuardError):
        resume.validate_source(row, "DCE.I2701", NOW)


@pytest.mark.parametrize(
    "paused,control_request,fenced",
    [
        (True, "later-other-pause", False),
        (False, "later-other-resume", False),
        (True, "arch008-deadline-20261116-pause", True),
        (True, "arch008-deadline-20261116-resume", False),
        (False, "arch008-deadline-20261116-pause", False),
    ],
)
def test_later_pause_or_unknown_fence_never_overridden(paused, control_request, fenced):
    with pytest.raises(resume.ResumeGuardError):
        resume.validate_control({"paused": paused, "request_id": control_request, "fenced": fenced})


def test_exact_completed_resume_replay_has_no_enqueue_or_consume(monkeypatch):
    statements = []

    class Connection:
        def execute(self, statement):
            statements.append(str(statement))

    def rows(c, sql, **params):
        if "status='PENDING'" in sql:
            return []
        return [{"command": "resume", "payload": {}, "status": "COMPLETED"}]

    monkeypatch.setattr(resume, "select", rows)
    monkeypatch.setattr(resume.OperatorPort, "submit", lambda *args, **kwargs: pytest.fail("REPLAY_MUST_NOT_ENQUEUE"))
    monkeypatch.setattr(
        resume.OperatorProcessor, "process_pending", lambda *args, **kwargs: pytest.fail("REPLAY_MUST_NOT_CONSUME")
    )
    result = resume.consume_exact_resume(
        Connection(), {"paused": False, "fenced": False, "request_id": resume.MANIFEST["resume_request"]}
    )
    assert result == "ALREADY_COMPLETED_NO_NEW_EFFECT"
    assert len(statements) == 1 and statements[0].startswith("LOCK TABLE")


@pytest.mark.parametrize("execute", [False, True])
def test_checkpoint_select_uses_existing_read_role_and_restores_owner(monkeypatch, execute):
    statements = []

    class Connection:
        def execute(self, sql):
            statements.append(str(sql))

    def sources(c):
        if execute:
            assert statements == ["SET LOCAL ROLE fao_agent_worker"]
        else:
            assert statements == []
        return [{"synthetic": True}]

    monkeypatch.setattr(resume, "current_sources", sources)
    assert resume.source_read(Connection(), execute) == [{"synthetic": True}]
    assert statements == (["SET LOCAL ROLE fao_agent_worker", "SET LOCAL ROLE fao_business_owner"] if execute else [])


def test_new_process_queued_run_can_materialize_fresh_current_source():
    row = fixture()
    row["created_at"] = (NOW - timedelta(seconds=61)).isoformat()
    result = resume.validate_source(row, "DCE.I2701", NOW)
    assert result["instrument"] == "DCE.I2701"
    assert result["snapshot_at"] == row["content"]["snapshot_at"]


@pytest.mark.parametrize(
    "created",
    [
        (resume.STARTED - timedelta(microseconds=1)).isoformat(),
        (NOW + timedelta(microseconds=1)).isoformat(),
        (NOW - timedelta(seconds=1)).isoformat(),
    ],
)
def test_queued_creation_must_be_new_process_nonfuture_and_before_materialization(created):
    row = fixture()
    row["created_at"] = created
    with pytest.raises(resume.ResumeGuardError):
        resume.validate_source(row, "DCE.I2701", NOW)


def test_queue_age_does_not_waive_old_source():
    row = fixture()
    row["created_at"] = (NOW - timedelta(seconds=61)).isoformat()
    row["content"]["quote_records"][0]["event_time"] = (NOW - timedelta(seconds=31)).isoformat()
    with pytest.raises(resume.ResumeGuardError, match="STALE_OR_FUTURE_SOURCE_TIME"):
        resume.validate_source(row, "DCE.I2701", NOW)
