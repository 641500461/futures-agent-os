from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters.tqsdk_quotes import TqQuoteFact, _quote_payload, normalize_tq_quote
from futures_agent_os.adapters.tqsdk_session_status import assess_tq_session, observed_open_calendar
from futures_agent_os.reference_market_data import Exchange, TradingDateService, Variety
from futures_agent_os.shared_kernel import Failure, RecordedAt, ShanghaiTimestamp


def fact(at="2026-11-11T10:00:00+08:00", *, day=None, night=()):
    source = datetime.fromisoformat(at)
    return TqQuoteFact(
        "DCE.i2701",
        "DCE.i2701",
        "I",
        source,
        source.astimezone(UTC),
        Decimal("800"),
        Decimal("799.5"),
        Decimal("800"),
        Decimal("10"),
        Decimal("10"),
        trading_time={
            "day": (("09:00:00", "10:15:00"), ("10:30:00", "11:30:00"), ("13:30:00", "15:00:00"))
            if day is None
            else day,
            "night": night,
        },
    )


@pytest.mark.parametrize(
    "clock,expected",
    [
        ("09:00:00", "OPEN"),
        ("10:14:59", "OPEN"),
        ("10:15:00", "CLOSED"),
        ("10:29:59", "CLOSED"),
        ("10:30:00", "OPEN"),
        ("11:30:00", "CLOSED"),
        ("12:00:00", "CLOSED"),
        ("13:30:00", "OPEN"),
        ("15:00:00", "CLOSED"),
    ],
)
def test_provider_session_boundaries_and_breaks(clock, expected):
    assert assess_tq_session(fact(f"2026-11-11T{clock}+08:00")).state == expected


def test_missing_stale_and_future_observations_do_not_permit_trading():
    current = fact()
    assert assess_tq_session(replace(current, trading_time=None)).state == "UNKNOWN"
    assert assess_tq_session(current, at=current.acquired_at + timedelta(days=3)).reason == "SOURCE_OBSERVATION_STALE"
    assert assess_tq_session(current, at=current.acquired_at - timedelta(seconds=1)).state == "UNKNOWN"
    assert (
        assess_tq_session(replace(current, source_time=current.source_time + timedelta(seconds=1))).state == "UNKNOWN"
    )


def test_night_clocks_keep_actual_midnight_and_never_guess_trading_date():
    quote = fact("2026-11-14T01:00:00+08:00", night=(("21:00:00", "26:30:00"),))
    status = assess_tq_session(quote)
    assert status.is_open
    assert status.active_start.isoformat() == "2026-11-13T21:00:00+08:00"
    assert status.active_end.isoformat() == "2026-11-14T02:30:00+08:00"
    with pytest.raises(ValueError, match="night trading date"):
        observed_open_calendar(quote, Variety(Exchange.DCE, "I", "iron ore"))


@pytest.mark.parametrize(
    "periods",
    [
        (("09:00:00", "08:00:00"),),
        (("09:00:00", "49:00:00"),),
        (("09:00:00", "10:00:00"), ("09:30:00", "11:00:00")),
        (("oops", "10:00:00"),),
    ],
)
def test_invalid_provider_periods_are_unknown(periods):
    assert assess_tq_session(fact(day=periods)).state == "UNKNOWN"


def test_observed_day_calendar_resolves_exact_variety_and_provenance():
    quote = fact()
    variety = Variety(Exchange.DCE, "I", "iron ore")
    calendar = observed_open_calendar(quote, variety)
    assert calendar.schedules[0].provenance.acquired_at.value == quote.acquired_at
    result = TradingDateService(calendar).resolve(
        variety, ShanghaiTimestamp.from_iso("2026-11-11T10:00:00+08:00"), RecordedAt.from_datetime(quote.acquired_at)
    )
    assert not isinstance(result, Failure)
    assert str(result.trading_date) == "2026-11-11"
    with pytest.raises(ValueError, match="exact quote variety"):
        observed_open_calendar(quote, Variety(Exchange.DCE, "LH", "hog"))
    with pytest.raises(ValueError, match="fresh open"):
        observed_open_calendar(replace(quote, trading_time=None), variety)


def test_optional_quote_metadata_is_copied_and_serialized():
    ref = SimpleNamespace(
        datetime="2026-11-11 10:00:00.000000",
        underlying_symbol="DCE.i2701",
        last_price=800,
        bid_price1=799.5,
        ask_price1=800,
        bid_volume1=10,
        ask_volume1=10,
        trading_time=SimpleNamespace(day=[["09:00:00", "11:30:00"]], night=[]),
    )
    payload = _quote_payload(ref)
    quote = normalize_tq_quote("DCE.i2701", payload, acquired_at=datetime.fromisoformat("2026-11-11T02:00:00+00:00"))
    assert quote.trading_time["day"] == (("09:00:00", "11:30:00"),)
    ref.trading_time.day[0][0] = "08:00:00"
    assert quote.to_dict()["trading_time"]["day"] == (("09:00:00", "11:30:00"),)


def test_provider_dated_calendar_skips_source_holidays_and_proves_next_day():
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import TqTradingDays

    quote = fact("2026-11-13T10:00:00+08:00")
    days = TqTradingDays(
        tuple((date(2026, 11, day), trading) for day, trading in ((13, True), (14, False), (15, False), (16, True))),
        quote.acquired_at - timedelta(seconds=1),
    )
    calendar = observed_open_calendar(quote, Variety(Exchange.DCE, "I", "iron ore"), trading_days=days)
    assert [str(item.trading_date) for item in calendar.schedules] == ["2026-11-13", "2026-11-16"]
    assert [item.calendar_date for item in calendar.closures] == [date(2026, 11, 14), date(2026, 11, 15)]
    with pytest.raises(ValueError, match="after the quote"):
        observed_open_calendar(
            quote,
            Variety(Exchange.DCE, "I", "iron ore"),
            trading_days=replace(days, acquired_at=quote.acquired_at + timedelta(seconds=1)),
        )


def test_provider_dated_calendar_rejects_missing_days_and_string_flags():
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import TqTradingDays

    with pytest.raises(ValueError, match="contiguous"):
        TqTradingDays(((date(2026, 11, 11), True), (date(2026, 11, 13), True)), fact().acquired_at)
    with pytest.raises(ValueError, match="booleans"):
        TqTradingDays(((date(2026, 11, 11), "False"),), fact().acquired_at)


def test_calendar_fetch_closes_source_and_preserves_published_flags():
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import fetch_tq_trading_days

    class Frame:
        def to_dict(self, _):
            return [{"date": datetime(2026, 11, 11), "trading": True}]

    class Api:
        closed = False

        def get_trading_calendar(self, **kwargs):
            assert kwargs == {"start_dt": date(2026, 11, 11), "end_dt": date(2026, 11, 11)}
            return Frame()

        def close(self):
            self.closed = True

    api = Api()
    days = fetch_tq_trading_days(
        start_date=date(2026, 11, 11),
        end_date=date(2026, 11, 11),
        account="test",
        password="test",
        api_factory=lambda *_: api,
    )
    assert days.rows == ((date(2026, 11, 11), True),)
    assert api.closed
    with pytest.raises(ValueError, match="unavailable or invalid"):
        fetch_tq_trading_days(
            start_date=date(2026, 11, 11),
            end_date=date(2026, 11, 12),
            account="test",
            password="test",
            api_factory=lambda *_: api,
        )
    assert api.closed


@pytest.mark.parametrize("source_text", ["2026-11-13T21:15:00+08:00", "2026-11-14T01:00:00+08:00"])
def test_fresh_friday_night_uses_published_monday_and_survives_midnight(source_text):
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import TqTradingDays

    quote = fact(source_text, night=(("21:00:00", "26:30:00"),))
    days = TqTradingDays(
        tuple(
            (date(2026, 11, day), trading)
            for day, trading in ((13, True), (14, False), (15, False), (16, True), (17, True))
        ),
        quote.acquired_at - timedelta(seconds=1),
    )
    variety = Variety(Exchange.DCE, "I", "iron ore")
    calendar = observed_open_calendar(quote, variety, trading_days=days)
    result = TradingDateService(calendar).resolve(
        variety, ShanghaiTimestamp.from_iso(source_text), RecordedAt.from_datetime(quote.acquired_at)
    )
    assert not isinstance(result, Failure)
    assert str(result.trading_date) == "2026-11-16"
    assert [str(s.trading_date) for s in calendar.schedules] == ["2026-11-16", "2026-11-17"]
    assert calendar.schedules[0].sessions[0].name == "provider-observed-night-1"
    assert all(not session.name.startswith("provider-observed-night") for session in calendar.schedules[1].sessions)
    assert date(2026, 11, 15) in {closure.calendar_date for closure in calendar.closures}
    assert date(2026, 11, 14) not in {closure.calendar_date for closure in calendar.closures}


def test_fresh_night_skips_published_holiday_and_refuses_absent_next_date():
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import TqTradingDays

    quote = fact("2026-11-13T21:15:00+08:00", night=(("21:00:00", "23:00:00"),))
    days = TqTradingDays(
        tuple(
            (date(2026, 11, day), trading)
            for day, trading in ((13, True), (14, False), (15, False), (16, False), (17, True))
        ),
        quote.acquired_at - timedelta(seconds=1),
    )
    variety = Variety(Exchange.DCE, "I", "iron ore")
    calendar = observed_open_calendar(quote, variety, trading_days=days)
    assert str(calendar.schedules[0].trading_date) == "2026-11-17"
    assert date(2026, 11, 16) in {closure.calendar_date for closure in calendar.closures}
    with pytest.raises(ValueError, match="following trading date"):
        observed_open_calendar(quote, variety, trading_days=replace(days, rows=days.rows[:4]))
    with pytest.raises(ValueError, match="after the quote"):
        observed_open_calendar(
            quote, variety, trading_days=replace(days, acquired_at=quote.acquired_at + timedelta(seconds=1))
        )
