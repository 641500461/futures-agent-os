"""Offline fixed-window scheduling checks; no account data or adapters."""

import importlib.util
import json
from pathlib import Path
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
import pytest

spec = importlib.util.spec_from_file_location("schedule_check_local", Path(__file__).with_name("schedule_check.py"))
assert spec and spec.loader
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
TZ = ZoneInfo("Asia/Shanghai")


def record(
    origin="SCHEDULE",
    due="2026-12-15T09:00:00+08:00",
    created="2026-12-15T09:01:30+08:00",
    run="synthetic-1",
    instrument="DCE.LH2701",
):
    return {
        "run_id": run,
        "instrument": instrument,
        "trigger_origin": origin,
        "scheduled_for": due,
        "created_at": created,
        "trading_date": "2026-12-15",
    }


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-12-14T16:00:39+08:00", "2026-12-15T15:00:00+08:00"),
        ("2026-12-15T16:00:00+08:00", "2026-12-16T15:00:00+08:00"),
    ],
)
def test_fixed_full_window_counts(start, end):
    result = m.schedule_check([], start, end)
    assert result["SCHEDULE"]["nominal_slots"] == 371
    assert result["SCHEDULE"]["inside_09_23"]["nominal_slots"] == 338
    assert result["SCHEDULE"]["outside_09_23"]["nominal_slots"] == 33
    assert result["SCHEDULE"]["missing_enqueues"] == 371
    assert result["SYSTEM"]["nominal_slots"] is None
    json.dumps(result)


@pytest.mark.parametrize(
    "end,warmup,open_slots,missing", [("09:01:00", 10, 0, 0), ("09:02:00", 0, 10, 0), ("09:10:00", 0, 0, 10)]
)
def test_first_slot_warmup_and_unfinished_slot_are_not_final_missing(end, warmup, open_slots, missing):
    result = m.schedule_check([], "2026-12-15T09:00:00+08:00", f"2026-12-15T{end}+08:00")["SCHEDULE"]
    assert result["warmup_not_due"] == warmup
    assert result["open_slot_unobserved"] == open_slots
    assert result["missing_enqueues"] == missing


def test_records_datetime_iso_duplicate_and_system_separation():
    r = record()
    same = dict(r)
    second = record(run="synthetic-2")
    second["created_at"] = datetime(2026, 12, 15, 9, 1, 31, tzinfo=TZ)
    system = record(origin="SYSTEM", run="synthetic-source", created="2026-12-15T09:00:01+08:00")
    result = m.schedule_check([r, same, second, system], "2026-12-15T09:00:00+08:00", "2026-12-15T09:10:00+08:00")
    assert result["SCHEDULE"]["observed_slots"] == 1
    assert result["SCHEDULE"]["duplicate_enqueues"] == 1
    assert result["SCHEDULE"]["repeated_input_rows"] == 1
    assert result["SCHEDULE"]["missing_enqueues"] == 9
    assert result["SYSTEM"]["records"] == 1
    assert result["SYSTEM"]["missing_enqueues"] is None


def test_unexpected_non_slot_and_too_early_first_enqueue():
    records = [record(due="2026-12-15T09:05:00+08:00"), record(run="early", created="2026-12-15T09:00:01+08:00")]
    result = m.schedule_check(records, "2026-12-15T09:00:00+08:00", "2026-12-15T09:10:00+08:00")["SCHEDULE"]
    assert result["unexpected_records"] == 2
    assert result["observed_slots"] == 0


def test_no_pig_night_and_cross_midnight_26_30():
    result = m.schedule_check([], "2026-12-15T23:00:00+08:00", "2026-12-16T02:30:00+08:00")
    assert result["SCHEDULE"]["nominal_slots"] == 33
    assert result["SCHEDULE"]["outside_09_23"]["nominal_slots"] == 33
    assert result["by_instrument"]["DCE.LH2701"]["nominal_slots"] == 0
    assert result["by_instrument"]["SHFE.AU2702"]["nominal_slots"] == 21
    assert result["by_instrument"]["SHFE.CU2701"]["nominal_slots"] == 12


@pytest.mark.parametrize(
    "start,end",
    [
        ("2026-12-13T21:00:00+08:00", "2026-12-14T15:00:00+08:00"),
        ("2026-12-16T21:00:00+08:00", "2026-12-17T15:00:00+08:00"),
        ("2026-12-15T09:00:00", "2026-12-15T10:00:00+08:00"),
    ],
)
def test_no_extrapolation_or_naive_time(start, end):
    with pytest.raises(ValueError):
        m.schedule_check([], start, end)


def test_retained_redacted_prior_window():
    data = json.loads(Path(__file__).with_name("prior-observe.json").read_text())
    result = m.schedule_check(data["records"], data["range_start"], data["observed_before"])
    assert result["SCHEDULE"]["nominal_slots"] == 371
    assert result["SCHEDULE"]["records"] == 363
    assert result["SCHEDULE"]["observed_slots"] == 363
    assert result["SCHEDULE"]["missing_enqueues"] == 8
    assert result["SCHEDULE"]["duplicate_enqueues"] == 0
    assert result["SCHEDULE"]["unexpected_records"] == 0
    assert result["SYSTEM"]["records"] == 9
    assert "quote" in result["caveat"].lower()


def test_enqueue_after_slot_end_is_observed_late_not_erased():
    late = record(created="2026-12-15T09:10:00.001+08:00")
    result = m.schedule_check([late], "2026-12-15T09:00:00+08:00", "2026-12-15T09:11:00+08:00")["SCHEDULE"]
    assert result["observed_slots"] == 1
    assert result["late_enqueue_records"] == 1
    assert result["unexpected_records"] == 0
    assert result["missing_enqueues"] == 9
    assert result["open_slot_unobserved"] == 10


def test_first_slot_exact_eligibility_cutoff_is_still_unobserved_warmup():
    result = m.schedule_check([], "2026-12-15T09:00:00+08:00", "2026-12-15T09:01:30+08:00")["SCHEDULE"]
    assert result["warmup_not_due"] == 10
    assert result["open_slot_unobserved"] == 0


def test_protocol_ten_minute_finalization_tail_has_no_new_slots():
    result = m.schedule_check([], "2026-12-15T20:55:00+08:00", "2026-12-16T15:10:00+08:00")
    assert result["SCHEDULE"]["nominal_slots"] == 371
    assert result["SCHEDULE"]["missing_enqueues"] == 371
    assert result["SCHEDULE"]["open_slot_unobserved"] == 0
    tail = m.schedule_check([], "2026-12-16T15:00:00+08:00", "2026-12-16T15:10:00+08:00")
    assert tail["SCHEDULE"]["nominal_slots"] == 0


def test_metadata_paths_bound_to_repository_root_for_archived_copy():
    code = Path(__file__).with_name("schedule_check.py").read_text()
    namespace = {
        "__file__": str(m.ROOT / "evidence/arch-008/2026-12-15/review-evidence/schedule_check.py"),
        "__name__": "offline_archived_copy_test",
    }
    exec(compile(code, namespace["__file__"], "exec"), namespace)
    assert namespace["ROOT"] == m.ROOT
    assert namespace["SOURCE_BINDING"] == m.SOURCE_BINDING
