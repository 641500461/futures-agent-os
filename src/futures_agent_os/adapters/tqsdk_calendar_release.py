"""Strict loader for operator-reviewed, dated TqSdk trading calendars."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
import json
from pathlib import Path

from futures_agent_os.reference_market_data import (
    CalendarClosure,
    CalendarReferenceEvent,
    CalendarReferenceEventKind,
    ClosureKind,
    Exchange,
    InstrumentRegistry,
    ReferenceProvenance,
    SessionPhase,
    SessionPhaseOccurrence,
    TradingCalendar,
    TradingDaySchedule,
    TradingSessionOccurrence,
    Variety,
    trading_calendar_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, Failure, RecordedAt, ShanghaiTimestamp, TradingDate


TQ_CALENDAR_RELEASE_SCHEMA = "tqsdk-trading-calendar-release-v1"


def load_tq_trading_calendar(
    path: Path,
    *,
    instrument_registry: InstrumentRegistry,
    as_of: RecordedAt,
) -> TradingCalendar:
    """Load explicit dated schedules; never infer weekdays or trading dates."""

    if not isinstance(path, Path):
        raise TypeError("calendar release path must be a Path")
    if not isinstance(instrument_registry, InstrumentRegistry) or not isinstance(as_of, RecordedAt):
        raise TypeError("calendar release requires InstrumentRegistry and RecordedAt")
    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("TqSdk calendar release is unreadable JSON") from error
    root = _object(
        payload,
        {"schema_version", "release_version", "schedules", "closures", "reference_events"},
        "calendar release",
    )
    if _text(root["schema_version"], "schema_version") != TQ_CALENDAR_RELEASE_SCHEMA:
        raise ValueError("TqSdk calendar release schema_version is unsupported")
    release_version = _positive_int(root["release_version"], "release_version")
    raw_schedules = _list(root["schedules"], "schedules", non_empty=True)
    raw_closures = _list(root["closures"], "closures")
    raw_events = _list(root["reference_events"], "reference_events")
    schedules = tuple(_schedule(item, instrument_registry=instrument_registry, as_of=as_of) for item in raw_schedules)
    closures = tuple(_closure(item, as_of=as_of) for item in raw_closures)
    events = tuple(_reference_event(item, as_of=as_of) for item in raw_events)
    digest = trading_calendar_content_sha256(schedules, closures, events)
    return TradingCalendar(
        EntityId.deterministic("trading_calendar", f"tqsdk:{release_version}:{digest}"),
        release_version,
        schedules,
        closures,
        events,
        digest,
    )


def _schedule(
    value: object,
    *,
    instrument_registry: InstrumentRegistry,
    as_of: RecordedAt,
) -> TradingDaySchedule:
    raw = _object(
        value,
        {
            "variety",
            "trading_date",
            "sessions",
            "event_time",
            "version",
            "provenance",
            "revision_ref",
            "adjustment_ref",
            "supersedes",
        },
        "schedule",
    )
    variety_alias = _text(raw["variety"], "schedule.variety")
    outcome = instrument_registry.resolve(variety_alias, as_of)
    if isinstance(outcome, Failure) or not isinstance(outcome.target, Variety):
        reason = outcome.reason_code.value if isinstance(outcome, Failure) else "NOT_EXACT_VARIETY"
        raise ValueError(f"calendar schedule variety is not visible: {reason}")
    sessions_raw = _list(raw["sessions"], "schedule.sessions", non_empty=True)
    provenance = _provenance(raw["provenance"], as_of=as_of)
    adjustment = raw["adjustment_ref"]
    if adjustment is not None:
        adjustment = _text(adjustment, "schedule.adjustment_ref")
    supersedes_raw = _list(raw["supersedes"], "schedule.supersedes")
    supersedes = tuple(
        EntityId.deterministic("trading_calendar_revision", _text(item, "schedule.supersedes item"))
        for item in supersedes_raw
    )
    return TradingDaySchedule(
        outcome.target.exchange,
        outcome.target,
        TradingDate.parse(_text(raw["trading_date"], "schedule.trading_date")),
        tuple(_session(item) for item in sessions_raw),
        ShanghaiTimestamp.from_iso(_text(raw["event_time"], "schedule.event_time")),
        _positive_int(raw["version"], "schedule.version"),
        provenance,
        EntityId.deterministic("trading_calendar_revision", _text(raw["revision_ref"], "schedule.revision_ref")),
        adjustment,
        supersedes,
    )


def _session(value: object) -> TradingSessionOccurrence:
    raw = _object(value, {"name", "phases"}, "session")
    phases_raw = _list(raw["phases"], "session.phases", non_empty=True)
    return TradingSessionOccurrence(_text(raw["name"], "session.name"), tuple(_phase(item) for item in phases_raw))


def _phase(value: object) -> SessionPhaseOccurrence:
    raw = _object(value, {"phase", "starts_at", "ends_at"}, "phase")
    try:
        phase = SessionPhase(_text(raw["phase"], "phase.phase"))
    except ValueError as error:
        raise ValueError("phase.phase is unsupported") from error
    return SessionPhaseOccurrence(
        phase,
        ShanghaiTimestamp.from_iso(_text(raw["starts_at"], "phase.starts_at")),
        ShanghaiTimestamp.from_iso(_text(raw["ends_at"], "phase.ends_at")),
    )


def _closure(value: object, *, as_of: RecordedAt) -> CalendarClosure:
    raw = _object(
        value,
        {"exchange", "calendar_date", "kind", "event_time", "version", "provenance", "revision_ref", "supersedes"},
        "closure",
    )
    try:
        exchange = Exchange(_text(raw["exchange"], "closure.exchange"))
        kind = ClosureKind(_text(raw["kind"], "closure.kind"))
        calendar_date = date.fromisoformat(_text(raw["calendar_date"], "closure.calendar_date"))
    except ValueError as error:
        raise ValueError("closure exchange, kind, or calendar_date is invalid") from error
    supersedes = tuple(
        EntityId.deterministic("trading_calendar_revision", _text(item, "closure.supersedes item"))
        for item in _list(raw["supersedes"], "closure.supersedes")
    )
    return CalendarClosure(
        exchange,
        calendar_date,
        kind,
        ShanghaiTimestamp.from_iso(_text(raw["event_time"], "closure.event_time")),
        _positive_int(raw["version"], "closure.version"),
        _provenance(raw["provenance"], as_of=as_of),
        EntityId.deterministic("trading_calendar_revision", _text(raw["revision_ref"], "closure.revision_ref")),
        supersedes,
    )


def _reference_event(value: object, *, as_of: RecordedAt) -> CalendarReferenceEvent:
    raw = _object(
        value,
        {"exchange", "trading_date", "kind", "reference_ref", "event_time", "version", "provenance"},
        "reference event",
    )
    try:
        exchange = Exchange(_text(raw["exchange"], "reference_event.exchange"))
        kind = CalendarReferenceEventKind(_text(raw["kind"], "reference_event.kind"))
    except ValueError as error:
        raise ValueError("reference event exchange or kind is invalid") from error
    return CalendarReferenceEvent(
        exchange,
        TradingDate.parse(_text(raw["trading_date"], "reference_event.trading_date")),
        kind,
        _text(raw["reference_ref"], "reference_event.reference_ref"),
        ShanghaiTimestamp.from_iso(_text(raw["event_time"], "reference_event.event_time")),
        _positive_int(raw["version"], "reference_event.version"),
        _provenance(raw["provenance"], as_of=as_of),
    )


def _provenance(value: object, *, as_of: RecordedAt) -> ReferenceProvenance:
    raw = _object(
        value,
        {"source_ref", "acquired_at", "source_published_at", "source_revision"},
        "provenance",
    )
    published = raw["source_published_at"]
    revision = raw["source_revision"]
    result = ReferenceProvenance(
        _text(raw["source_ref"], "provenance.source_ref"),
        RecordedAt.parse(_text(raw["acquired_at"], "provenance.acquired_at")),
        RecordedAt.parse(_text(published, "provenance.source_published_at")) if published is not None else None,
        _text(revision, "provenance.source_revision") if revision is not None else None,
    )
    if not result.is_visible_at(as_of):
        raise ValueError("calendar provenance is not visible at as_of")
    return result


def _object(value: object, keys: set[str], label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be an object")
    if set(value) != keys:
        raise ValueError(f"{label} fields are incomplete or unexpected")
    return value


def _list(value: object, label: str, *, non_empty: bool = False) -> list[object]:
    if not isinstance(value, list) or (non_empty and not value):
        raise ValueError(f"{label} must be {'a non-empty' if non_empty else 'a'} list")
    return value


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{label} must be canonical text")
    return value


def _positive_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


__all__ = ["TQ_CALENDAR_RELEASE_SCHEMA", "load_tq_trading_calendar"]
