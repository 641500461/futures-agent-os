"""Automatic local session guard from source periods and fresh observations.

Source periods are templates, not dated exchange calendars. Fresh observations
bind an open interval to an actual calendar date. No weekday or night-session
trading-date inference is performed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import re
import hashlib
import json
from zoneinfo import ZoneInfo

from .tqsdk_quotes import TqQuoteFact, _credentials, _sdk_api

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_CLOCK = re.compile(r"([0-9]{2}):([0-9]{2}):([0-9]{2})\Z")


@dataclass(frozen=True, slots=True)
class TqSessionStatus:
    actual_contract: str
    state: str
    reason: str
    assessed_at: datetime
    source_at: datetime
    acquired_at: datetime
    active_start: datetime | None = None
    active_end: datetime | None = None
    source_ref: str = "tqsdk:quote:trading_time"

    @property
    def is_open(self) -> bool:
        return self.state == "OPEN"

    def to_dict(self) -> dict[str, object]:
        return {
            "actual_contract": self.actual_contract,
            "state": self.state,
            "reason": self.reason,
            "assessed_at": self.assessed_at.isoformat(),
            "source_at": self.source_at.isoformat(),
            "acquired_at": self.acquired_at.isoformat(),
            "active_start": self.active_start.isoformat() if self.active_start else None,
            "active_end": self.active_end.isoformat() if self.active_end else None,
            "source_ref": self.source_ref,
            "trading_date_inferred": False,
        }


def _seconds(clock: str) -> int:
    match = _CLOCK.fullmatch(clock)
    if match is None:
        raise ValueError("malformed source session clock")
    hour, minute, second = map(int, match.groups())
    if hour > 47 or minute > 59 or second > 59:
        raise ValueError("invalid source session clock")
    return hour * 3600 + minute * 60 + second


def assess_tq_session(
    fact: TqQuoteFact,
    *,
    at: datetime | None = None,
    max_age_seconds: int = 30,
) -> TqSessionStatus:
    """Permit a fresh observed interval; stale/absent data never permit orders.

    Boundary policy is start-inclusive/end-exclusive. Provider 25:00 clocks
    retain their next-calendar-day meaning. The two date anchors below describe
    the same clock template across midnight, not a prior trading day.
    """
    now = at or fact.acquired_at
    if now.tzinfo is None or now.utcoffset() is None or max_age_seconds < 1:
        raise ValueError("session assessment requires aware time and positive freshness")
    now = now.astimezone(_SHANGHAI)

    def status(state: str, reason: str, interval=None) -> TqSessionStatus:
        return TqSessionStatus(
            fact.actual_contract,
            state,
            reason,
            now,
            fact.source_time,
            fact.acquired_at,
            interval[0] if interval else None,
            interval[1] if interval else None,
        )

    if fact.trading_time is None:
        return status("UNKNOWN", "SOURCE_SESSION_METADATA_MISSING")
    try:
        periods = []
        for name in ("day", "night"):
            offsets = [(_seconds(start), _seconds(end)) for start, end in fact.trading_time[name]]
            if any(start >= end for start, end in offsets):
                raise ValueError("source session interval must progress forward")
            if name == "day" and any(end > 86400 for _, end in offsets):
                raise ValueError("source day session exceeds its calendar day")
            periods.extend(offsets)
    except ValueError, KeyError, TypeError:
        return status("UNKNOWN", "SOURCE_SESSION_METADATA_INVALID")
    if not periods:
        return status("UNKNOWN", "SOURCE_SESSION_METADATA_EMPTY")
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    intervals = sorted(
        {
            (anchor + timedelta(seconds=start), anchor + timedelta(seconds=end))
            for anchor in (midnight - timedelta(days=1), midnight)
            for start, end in periods
        }
    )
    if any(left[1] > right[0] for left, right in zip(intervals, intervals[1:])):
        return status("UNKNOWN", "SOURCE_SESSION_METADATA_OVERLAPS")
    active = next((interval for interval in intervals if interval[0] <= now < interval[1]), None)
    if active is None:
        return status("CLOSED", "OUTSIDE_SOURCE_SESSION_PERIODS")
    if any(t.tzinfo is None or t.utcoffset() is None for t in (fact.source_time, fact.acquired_at)):
        return status("UNKNOWN", "OBSERVATION_TIME_INVALID", active)
    now_utc = now.astimezone(UTC)
    if not fact.source_time <= fact.acquired_at <= now_utc:
        return status("UNKNOWN", "OBSERVATION_TIME_INVALID", active)
    if (now_utc - fact.source_time).total_seconds() > max_age_seconds:
        return status("UNKNOWN", "SOURCE_OBSERVATION_STALE", active)
    if not active[0] <= fact.source_time < active[1]:
        return status("UNKNOWN", "SOURCE_OBSERVATION_OUTSIDE_ACTIVE_INTERVAL", active)
    return status("OPEN", "FRESH_OBSERVATION_IN_SOURCE_SESSION", active)


@dataclass(frozen=True, slots=True)
class TqTradingDays:
    rows: tuple[tuple[date, bool], ...]
    acquired_at: datetime
    source_ref: str = "tqsdk:api:get_trading_calendar"

    def __post_init__(self):
        if self.acquired_at.tzinfo is None or self.acquired_at.utcoffset() is None:
            raise ValueError("source calendar acquisition must be timezone-aware")
        if not self.rows or any(type(day) is not date or type(trading) is not bool for day, trading in self.rows):
            raise ValueError("source calendar rows require exact dates and booleans")
        dates = [day for day, _ in self.rows]
        if dates != sorted(set(dates)) or any(
            right - left != timedelta(days=1) for left, right in zip(dates, dates[1:])
        ):
            raise ValueError("source calendar rows must cover a contiguous unique date interval")


def fetch_tq_trading_days(
    *, start_date: date, end_date: date, account=None, password=None, api_factory=_sdk_api
) -> TqTradingDays:
    """Fetch the provider's published trading-date facts without retaining quotes."""
    if type(start_date) is not date or type(end_date) is not date or not start_date <= end_date:
        raise ValueError("source calendar requires an ordered date range")
    account, password = _credentials(account, password)
    api = api_factory(account, password)
    try:
        frame = api.get_trading_calendar(start_dt=start_date, end_dt=end_date)
        rows = tuple((row["date"].date(), row["trading"]) for row in frame.to_dict("records"))
        result = TqTradingDays(rows, datetime.now(UTC))
        if result.rows[0][0] != start_date or result.rows[-1][0] != end_date:
            raise ValueError("provider calendar did not return the entire requested date range")
        return result
    except Exception:
        raise ValueError("provider trading calendar unavailable or invalid") from None
    finally:
        api.close()


def observed_open_calendar(fact: TqQuoteFact, variety, *, trading_days: TqTradingDays | None = None):
    """Date provider periods using observed activity and published trading dates.

    A currently observed night belongs to the following source-published trading
    date. Future night occurrences are not created from recurring templates.
    """
    from futures_agent_os.reference_market_data import (
        CalendarClosure,
        ClosureKind,
        ReferenceProvenance,
        SessionPhase,
        SessionPhaseOccurrence,
        TradingCalendar,
        TradingDaySchedule,
        TradingSessionOccurrence,
        Variety,
        trading_calendar_content_sha256,
    )
    from futures_agent_os.shared_kernel import EntityId, RecordedAt, ShanghaiTimestamp, TradingDate
    from .tqsdk_quotes import _identity

    exchange, code, is_main = _identity(fact.actual_contract)
    if not isinstance(variety, Variety) or is_main or variety.exchange is not exchange or variety.code != code:
        raise ValueError("observed calendar requires the exact quote variety")
    status = assess_tq_session(fact)
    if not status.is_open or fact.trading_time is None:
        raise ValueError("observed calendar requires a fresh open source interval")
    source = fact.source_time.astimezone(_SHANGHAI)
    midnight = source.replace(hour=0, minute=0, second=0, microsecond=0)
    day_periods = tuple(
        (midnight + timedelta(seconds=_seconds(start)), midnight + timedelta(seconds=_seconds(end)))
        for start, end in fact.trading_time["day"]
    )
    is_day = any(start <= source < end for start, end in day_periods)
    night_periods: tuple[tuple[datetime, datetime], ...] = ()
    target_date = source.date()
    if not is_day:
        if trading_days is None:
            raise ValueError("night trading date needs explicit dated source evidence")
        if trading_days.acquired_at > fact.acquired_at:
            raise ValueError("provider calendar was acquired after the quote")
        if source.date() not in dict(trading_days.rows):
            raise ValueError("provider calendar does not cover the observed night date")
        assert status.active_start is not None
        anchor = status.active_start.replace(hour=0, minute=0, second=0, microsecond=0)
        following_dates = [day for day, trading in trading_days.rows if trading and day > anchor.date()]
        if not following_dates:
            raise ValueError("night trading date lacks a published following trading date")
        target_date = following_dates[0]
        night_periods = tuple(
            (anchor + timedelta(seconds=_seconds(start)), anchor + timedelta(seconds=_seconds(end)))
            for start, end in fact.trading_time["night"]
        )
        if not any(start <= source < end for start, end in night_periods):
            raise ValueError("source night period does not contain the fresh observation")
    # Source period content identifies a calendar occurrence. Quote values and
    # observation/fetch clocks identify evidence, not a newly published calendar.
    # Keep their exact quote link separately so PIT provenance remains truthful.
    period_identity = {
        "schema_version": "observed-source-periods-v2",
        "actual_contract": fact.actual_contract,
        "quote_source_ref": fact.source_ref,
        "variety": [variety.exchange.value, variety.code],
        "trading_date": target_date.isoformat(),
        "source_period_templates": dict(fact.trading_time),
        "day_periods": [
            ((start + (target_date - source.date())).isoformat(), (end + (target_date - source.date())).isoformat())
            for start, end in day_periods
        ],
        "observed_night_periods": [(start.isoformat(), end.isoformat()) for start, end in night_periods],
        "dated_source": None
        if trading_days is None
        else {
            "source_ref": trading_days.source_ref,
            "rows": [(day.isoformat(), trading) for day, trading in trading_days.rows],
        },
    }
    period_sha256 = hashlib.sha256(json.dumps(period_identity, sort_keys=True).encode()).hexdigest()
    quote_sha256 = hashlib.sha256(json.dumps(fact.to_dict(), sort_keys=True).encode()).hexdigest()
    provenance = ReferenceProvenance(
        "tqsdk:quote:observed-source-periods-v2:" + period_sha256,
        RecordedAt.from_datetime(fact.acquired_at),
        None,  # SDK observations do not expose a calendar publication timestamp.
        "observed-source-periods-v2:quote-sha256:" + quote_sha256,
    )
    sessions = tuple(
        TradingSessionOccurrence(
            f"provider-day-{index + 1}",
            (
                SessionPhaseOccurrence(
                    SessionPhase.CONTINUOUS,
                    ShanghaiTimestamp.from_iso(start.isoformat()),
                    ShanghaiTimestamp.from_iso(end.isoformat()),
                ),
            ),
        )
        for index, (start, end) in enumerate(day_periods)
    )

    def schedule_for(day, schedule_provenance):
        shift = day - source.date()
        dated_sessions = tuple(
            TradingSessionOccurrence(
                session.name,
                tuple(
                    SessionPhaseOccurrence(
                        phase.phase,
                        ShanghaiTimestamp.from_iso((phase.starts_at.value + shift).isoformat()),
                        ShanghaiTimestamp.from_iso((phase.ends_at.value + shift).isoformat()),
                    )
                    for phase in session.phases
                ),
            )
            for session in sessions
        )
        if not is_day and day == target_date:
            night_sessions = tuple(
                TradingSessionOccurrence(
                    f"provider-observed-night-{index + 1}",
                    (
                        SessionPhaseOccurrence(
                            SessionPhase.CONTINUOUS,
                            ShanghaiTimestamp.from_iso(start.isoformat()),
                            ShanghaiTimestamp.from_iso(end.isoformat()),
                        ),
                    ),
                )
                for index, (start, end) in enumerate(night_periods)
            )
            dated_sessions = night_sessions + dated_sessions
        return TradingDaySchedule(
            variety.exchange,
            variety,
            TradingDate.parse(day.isoformat()),
            dated_sessions,
            ShanghaiTimestamp.from_iso(source.isoformat()),
            1,
            schedule_provenance,
            EntityId.deterministic("trading_calendar_revision", schedule_provenance.source_ref + ":" + day.isoformat()),
        )

    if trading_days is None:
        schedules = (schedule_for(source.date(), provenance),)
        closures: tuple[CalendarClosure, ...] = ()
    else:
        if trading_days.acquired_at > fact.acquired_at:
            raise ValueError("provider calendar was acquired after the quote")
        dates = dict(trading_days.rows)
        if dates.get(target_date) is not True:
            raise ValueError("provider calendar does not affirm the observed trading date")
        calendar_provenance = ReferenceProvenance(
            provenance.source_ref + ":" + trading_days.source_ref,
            RecordedAt.from_datetime(fact.acquired_at),
            None,  # Fetch time is visibility, not source publication time.
            "provider-trading-dates-and-day-sessions-v2:quote-sha256:" + quote_sha256,
        )
        schedules = tuple(
            schedule_for(day, calendar_provenance)
            for day, trading in trading_days.rows
            if trading and day >= target_date
        )
        closures = tuple(
            CalendarClosure(
                variety.exchange,
                day,
                ClosureKind.HOLIDAY,
                ShanghaiTimestamp.from_iso(source.isoformat()),
                1,
                calendar_provenance,
                EntityId.deterministic(
                    "trading_calendar_revision", calendar_provenance.source_ref + ":closed:" + day.isoformat()
                ),
            )
            for day, trading in trading_days.rows
            if not trading
            and day >= source.date()
            and not any(start.date() <= day <= (end - timedelta(microseconds=1)).date() for start, end in night_periods)
        )
    digest = trading_calendar_content_sha256(schedules, closures, ())
    return TradingCalendar(EntityId.deterministic("trading_calendar", digest), 1, schedules, closures, (), digest)
