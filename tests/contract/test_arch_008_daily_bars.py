"""Native daily closure follows explicit trading-day spans, never label+24h."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, date
import json

import pytest

from test_arch_008_research_bars import inputs, grant
from futures_agent_os.adapters.tqsdk_research_bars import normalize_bars, store_research_bars
from futures_agent_os.reference_market_data import (
    TradingCalendar,
    TradingSessionOccurrence,
    SessionPhaseOccurrence,
    LocalFileDataStore,
    DatasetLayer,
)
from futures_agent_os.reference_market_data.trading_calendar import trading_calendar_content_sha256
from futures_agent_os.shared_kernel import EntityId, TradingDate, ShanghaiTimestamp

ACQUIRED = datetime(2026, 8, 26, 15, 42, tzinfo=UTC)


def daily_inputs(offsets=range(3)):
    _, instrument, tick, calendar = inputs()
    base = calendar.schedules[0]
    schedules = []
    for offset in offsets:
        sessions = tuple(
            TradingSessionOccurrence(
                s.name,
                tuple(
                    SessionPhaseOccurrence(
                        p.phase,
                        ShanghaiTimestamp.from_datetime(p.starts_at.value + timedelta(days=offset)),
                        ShanghaiTimestamp.from_datetime(p.ends_at.value + timedelta(days=offset)),
                    )
                    for p in s.phases
                ),
            )
            for s in base.sessions
        )
        schedules.append(
            replace(
                base,
                trading_date=TradingDate.parse((date(2026, 8, 25) + timedelta(days=offset)).isoformat()),
                sessions=sessions,
                revision_id=EntityId.deterministic("trading_calendar_revision", f"daily-fixture-{offset}"),
            )
        )
    calendar = TradingCalendar(
        EntityId.deterministic("trading_calendar", "daily-fixture"),
        1,
        tuple(schedules),
        (),
        (),
        trading_calendar_content_sha256(tuple(schedules), (), ()),
    )
    rows = []
    for index, offset in enumerate(offsets):
        label = datetime(2026, 8, 24, 16, tzinfo=UTC) + timedelta(days=offset)
        rows.append(
            {
                "id": 200 + index,
                "datetime": int(label.timestamp()) * 1000000000,
                "open": 100,
                "high": 103,
                "low": 99,
                "close": 102,
                "volume": 40,
                "open_oi": 200,
                "close_oi": 201,
            }
        )
    return rows, instrument, tick, calendar


def normalized(rows=None, calendar=None, acquired=ACQUIRED):
    original, instrument, tick, cal = daily_inputs()
    return normalize_bars(
        original if rows is None else rows,
        instrument=instrument,
        tick=tick,
        calendar=cal if calendar is None else calendar,
        acquired_at=acquired,
        duration_seconds=86400,
    )


def test_future_midnight_label_can_witness_already_started_successor_session():
    rows, _, _, _ = daily_inputs()
    assert datetime.fromtimestamp(rows[-1]["datetime"] // 1000000000, UTC) > ACQUIRED
    bars = normalized()
    assert len(bars) == 2
    assert bars[-1]["trading_date"] == "2026-08-26"
    assert [bar["next_trading_date"] for bar in bars] == ["2026-08-26", "2026-08-27"]
    assert bars[-1]["start"] == "2026-08-25T13:00:00+00:00" and bars[-1]["end"] == "2026-08-26T07:00:00+00:00"
    assert bars[-1]["provider_label_ns"] == str(rows[1]["datetime"])
    assert bars[-1]["expected_next_start"] == "2026-08-26T13:00:00+00:00"
    assert bars[-1]["provider_label_semantics"] == "CST_TRADING_DATE_MIDNIGHT"


def test_daily_store_preserves_native_fields_and_actual_availability(tmp_path):
    rows, instrument, tick, calendar = daily_inputs()
    manifest = store_research_bars(
        rows,
        instrument=instrument,
        tick=tick,
        calendar=calendar,
        grant=grant(),
        root=tmp_path,
        reference_ref="fixture:tick",
        acquired_at=ACQUIRED,
        ingested_at=ACQUIRED,
        duration_seconds=86400,
    )
    value = json.loads(LocalFileDataStore(tmp_path, DatasetLayer.NORMALIZED_PIT).get(manifest.dataset_id).content)
    assert value["duration_semantics"] == "EXPLICIT_TRADING_DAY_CALENDAR_SPAN"
    assert value["acquired_at"] == ACQUIRED.isoformat() and len(value["bars"]) == 2
    assert (
        value["bars"][0]["volume"] == "40"
        and value["bars"][0]["open_oi"] == "200"
        and value["bars"][0]["close_oi"] == "201"
    )
    assert manifest.coverage.end.value == datetime(2026, 8, 26, 7, tzinfo=UTC)


def test_daily_cannot_close_before_its_actual_day_session_end_or_before_successor_start():
    with pytest.raises(ValueError, match="SUCCESSOR|CLOSED"):
        normalized(acquired=datetime(2026, 8, 26, 6, 59, tzinfo=UTC))
    with pytest.raises(ValueError, match="SUCCESSOR"):
        normalized(acquired=datetime(2026, 8, 26, 12, 59, tzinfo=UTC))


def test_daily_skipped_source_day_or_calendar_day_fails_closed():
    rows, _, _, calendar = daily_inputs()
    with pytest.raises(ValueError, match="SEQUENCE"):
        normalized([rows[0], rows[2]])
    rows[2]["id"] = rows[1]["id"]
    with pytest.raises(ValueError, match="CALENDAR_TRADING_DAY_GAP"):
        normalized([rows[0], rows[2]])
    missing = replace(
        calendar,
        schedules=calendar.schedules[1:],
        expected_content_sha256=trading_calendar_content_sha256(calendar.schedules[1:], (), ()),
    )
    with pytest.raises(ValueError, match="CALENDAR_MISSING"):
        normalized(calendar=missing)


def test_daily_label_semantics_must_match_empirical_midnight_schema():
    rows, _, _, _ = daily_inputs()
    rows[0]["datetime"] += 3600 * 1000000000
    with pytest.raises(ValueError, match="LABEL_SEMANTICS"):
        normalized(rows)


def test_latest_provider_daily_row_is_never_promoted_without_successor_even_after_close():
    assert len(normalized(acquired=datetime(2026, 8, 27, 8, tzinfo=UTC))) == 2


@pytest.mark.parametrize("field,value", [("high", 98), ("open", float("nan")), ("volume", 1.5), ("close_oi", None)])
def test_daily_native_ohlc_volume_oi_invariants(field, value):
    rows, _, _, _ = daily_inputs()
    rows[0][field] = value
    with pytest.raises(ValueError):
        normalized(rows)


def test_daily_monday_span_uses_explicit_friday_night_not_label_plus24hours():
    rows, instrument, tick, calendar = daily_inputs()
    base = calendar.schedules[0]
    schedules = []
    # Literal test occurrences: Friday day; Monday's Friday night+Monday day; Tuesday.
    for day, day_offset, night_offset in [("2026-08-28", 3, 3), ("2026-08-31", 6, 4), ("2026-09-01", 7, 7)]:
        sessions = []
        for session in base.sessions:
            shift = timedelta(days=night_offset if session.name == "NIGHT" else day_offset)
            sessions.append(
                TradingSessionOccurrence(
                    session.name,
                    tuple(
                        SessionPhaseOccurrence(
                            phase.phase,
                            ShanghaiTimestamp.from_datetime(phase.starts_at.value + shift),
                            ShanghaiTimestamp.from_datetime(phase.ends_at.value + shift),
                        )
                        for phase in session.phases
                    ),
                )
            )
        schedules.append(
            replace(
                base,
                trading_date=TradingDate.parse(day),
                sessions=tuple(sessions),
                revision_id=EntityId.deterministic("trading_calendar_revision", "weekend:" + day),
            )
        )
    cal = TradingCalendar(
        EntityId.deterministic("trading_calendar", "weekend-daily"),
        1,
        tuple(schedules),
        (),
        (),
        trading_calendar_content_sha256(tuple(schedules), (), ()),
    )
    for row, day in zip(rows, ["2026-08-28", "2026-08-31", "2026-09-01"]):
        row["datetime"] = int(datetime.fromisoformat(day + "T00:00:00+08:00").timestamp()) * 1000000000
    bars = normalize_bars(
        rows,
        instrument=instrument,
        tick=tick,
        calendar=cal,
        acquired_at=datetime(2026, 8, 31, 15, 42, tzinfo=UTC),
        duration_seconds=86400,
    )
    assert bars[-1]["trading_date"] == "2026-08-31"
    assert bars[-1]["start"] == "2026-08-28T13:00:00+00:00" and bars[-1]["end"] == "2026-08-31T07:00:00+00:00"
    assert datetime.fromisoformat(bars[-1]["end"]) - datetime.fromisoformat(bars[-1]["start"]) == timedelta(hours=66)
