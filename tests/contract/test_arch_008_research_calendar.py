"""Bounded retrospective official-source compilation, never execution installation."""

from datetime import UTC, datetime
import hashlib
import importlib.util
import json

import pytest
from futures_agent_os.reference_market_data import TradingDateService
from futures_agent_os.shared_kernel import RecordedAt, ShanghaiTimestamp, Failure


def modules():
    values = []
    for name, path in [
        ("research_calendar", "scripts/prepare_arch008_research_calendar.py"),
        ("research_bar_cli", "scripts/capture_tqsdk_research_bars.py"),
    ]:
        spec = importlib.util.spec_from_file_location(name, path)
        value = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(value)
        values.append(value)
    return values


def calendar():
    compiler, _ = modules()
    return compiler.build_calendar(
        acquired_at=datetime(2026, 11, 4, 15, 59, tzinfo=UTC),
        source_ref="fixture:reviewed-official-rules-hours-327notice",
    )


def test_research_dates_holiday_no_night_and_declared_friday_monday_ownership():
    value = calendar()
    days = {day["trading_date"]: day for day in value["schedules"]}
    assert len(days) == 69 and min(days) == "2026-08-03" and max(days) == "2026-11-13"
    assert all(date not in days for date in ["2026-09-25", "2026-09-26", "2026-09-27", "2026-10-01", "2026-10-07"])
    assert [s["name"] for s in days["2026-09-28"]["sessions"]] == ["DAY"]
    assert [s["name"] for s in days["2026-10-08"]["sessions"]] == ["DAY"]
    assert days["2026-08-10"]["sessions"][0]["phases"][1]["starts_at"] == "2026-08-07T21:00:00+08:00"
    assert days["2026-09-29"]["sessions"][0]["phases"][1]["starts_at"] == "2026-09-28T21:00:00+08:00"
    assert days["2026-10-09"]["sessions"][0]["phases"][1]["starts_at"] == "2026-10-08T21:00:00+08:00"
    assert all(
        datetime.fromisoformat(s["phases"][1]["starts_at"]).weekday() != 6
        for day in days.values()
        for s in day["sessions"]
        if s["name"] == "NIGHT"
    )
    assert not any(
        s["phases"][1]["starts_at"].startswith(("2026-09-24T", "2026-09-30T"))
        for day in days.values()
        for s in day["sessions"]
        if s["name"] == "NIGHT"
    )


def test_real_hour_phases_and_saturday_spill_not_blocked_by_full_day_weekend_closure(tmp_path):
    _, cli = modules()
    value = calendar()
    p = tmp_path / "research.json"
    p.write_text(json.dumps(value))
    now = datetime(2026, 11, 4, 16, tzinfo=UTC)
    loaded = cli.load_contract_calendar(p, hashlib.sha256(p.read_bytes()).hexdigest(), now, instrument="SHFE.AG2612")
    service = TradingDateService(loaded)
    variety = loaded.schedules[0].variety
    # Explicit Friday overnight continues into Saturday02:30, assigned Monday.
    saturday = service.resolve(
        variety, ShanghaiTimestamp.from_iso("2026-08-08T01:00:00+08:00"), RecordedAt.from_datetime(now)
    )
    assert not isinstance(saturday, Failure) and str(saturday.trading_date.value) == "2026-08-10"
    assert isinstance(
        service.resolve(
            variety, ShanghaiTimestamp.from_iso("2026-08-08T12:00:00+08:00"), RecordedAt.from_datetime(now)
        ),
        Failure,
    )
    assert isinstance(
        service.resolve(
            variety, ShanghaiTimestamp.from_iso("2026-08-09T21:00:00+08:00"), RecordedAt.from_datetime(now)
        ),
        Failure,
    )
    day = next(s for s in value["schedules"] if s["trading_date"] == "2026-11-04")
    phases = [
        (p["starts_at"][11:16], p["ends_at"][11:16])
        for s in day["sessions"]
        for p in s["phases"]
        if p["phase"] == "CONTINUOUS"
    ]
    assert phases == [("21:00", "02:30"), ("09:00", "10:15"), ("10:30", "11:30"), ("13:30", "15:00")]


def test_research_calendar_acquired_now_cannot_be_replayed_as_historical_availability(tmp_path):
    _, cli = modules()
    value = calendar()
    p = tmp_path / "calendar.json"
    p.write_text(json.dumps(value))
    assert all(row["provenance"]["acquired_at"] == "2026-11-04T15:59:00+00:00" for row in value["schedules"])
    assert all("retrospective" in row["provenance"]["source_revision"] for row in value["schedules"])
    with pytest.raises(ValueError, match="not visible"):
        cli.load_contract_calendar(
            p,
            hashlib.sha256(p.read_bytes()).hexdigest(),
            datetime(2026, 11, 4, 15, 58, tzinfo=UTC),
            instrument="SHFE.AG2612",
        )
