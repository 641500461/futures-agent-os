"""Dated calendar releases are explicit and never inferred from weekdays."""

from datetime import UTC, datetime
from decimal import Decimal
import json

import pytest

from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.reference_market_data import TradingDateService, Variety
from futures_agent_os.shared_kernel import Failure, RecordedAt, ShanghaiTimestamp


_ACQUIRED = datetime(2026, 9, 18, 7, 0, tzinfo=UTC)
_AS_OF = RecordedAt.from_datetime(datetime(2026, 9, 18, 7, 0, 1, tzinfo=UTC))


def _candidate() -> TqContractMetadataCandidate:
    return TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        datetime(2026, 9, 18, 6, 59, 59, tzinfo=UTC),
        _ACQUIRED,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        datetime(2027, 1, 14, tzinfo=UTC),
        (("day", "09:00:00", "15:00:00"),),
    )


def _provenance() -> dict[str, object]:
    return {
        "source_ref": "evidence://operator/calendar/v1",
        "acquired_at": "2026-09-18T07:00:00Z",
        "source_published_at": "2026-09-18T06:00:00Z",
        "source_revision": "calendar-v1",
    }


def _payload() -> dict[str, object]:
    return {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 1,
        "schedules": [
            {
                "variety": "DCE.I",
                "trading_date": "2026-09-18",
                "sessions": [
                    {
                        "name": "DAY",
                        "phases": [
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-09-18T09:00:00+08:00",
                                "ends_at": "2026-09-18T10:15:00+08:00",
                            },
                            {
                                "phase": "BREAK",
                                "starts_at": "2026-09-18T10:15:00+08:00",
                                "ends_at": "2026-09-18T10:30:00+08:00",
                            },
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-09-18T10:30:00+08:00",
                                "ends_at": "2026-09-18T11:30:00+08:00",
                            },
                        ],
                    }
                ],
                "event_time": "2026-09-18T15:00:00+08:00",
                "version": 1,
                "provenance": _provenance(),
                "revision_ref": "DCE.I:2026-09-18:v1",
                "adjustment_ref": None,
                "supersedes": [],
            }
        ],
        "closures": [],
        "reference_events": [],
    }


def test_calendar_release_loads_explicit_session_and_resolves_trading_date(tmp_path) -> None:
    candidate = _candidate()
    instruments = build_tq_instrument_registry((candidate,))
    path = tmp_path / "calendar.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    calendar = load_tq_trading_calendar(path, instrument_registry=instruments, as_of=_AS_OF)
    variety_outcome = instruments.resolve("DCE.I", _AS_OF)
    assert isinstance(variety_outcome.target, Variety)
    resolved = TradingDateService(calendar).resolve(
        variety_outcome.target,
        ShanghaiTimestamp.from_iso("2026-09-18T09:30:00+08:00"),
        _AS_OF,
    )
    assert not isinstance(resolved, Failure)
    assert str(resolved.trading_date) == "2026-09-18"
    assert resolved.session_name == "DAY"


@pytest.mark.parametrize(
    "mutate",
    (
        lambda payload: payload["schedules"][0]["sessions"][0]["phases"][0].pop("ends_at"),
        lambda payload: payload["schedules"][0].update(variety="SHFE.RB"),
        lambda payload: payload["schedules"][0]["provenance"].update(acquired_at="2026-09-19T00:00:00Z"),
        lambda payload: payload["schedules"][0]["sessions"][0]["phases"][1].update(
            starts_at="2026-09-18T10:00:00+08:00"
        ),
    ),
)
def test_calendar_release_rejects_missing_unknown_future_or_overlap(tmp_path, mutate) -> None:
    instruments = build_tq_instrument_registry((_candidate(),))
    payload = _payload()
    mutate(payload)
    path = tmp_path / "bad-calendar.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises((TypeError, ValueError)):
        load_tq_trading_calendar(path, instrument_registry=instruments, as_of=_AS_OF)


def test_calendar_release_does_not_infer_an_unlisted_day(tmp_path) -> None:
    instruments = build_tq_instrument_registry((_candidate(),))
    path = tmp_path / "calendar.json"
    path.write_text(json.dumps(_payload()), encoding="utf-8")
    calendar = load_tq_trading_calendar(path, instrument_registry=instruments, as_of=_AS_OF)
    variety_outcome = instruments.resolve("DCE.I", _AS_OF)
    assert isinstance(variety_outcome.target, Variety)
    outcome = TradingDateService(calendar).resolve(
        variety_outcome.target,
        ShanghaiTimestamp.from_iso("2026-09-19T09:30:00+08:00"),
        _AS_OF,
    )
    assert isinstance(outcome, Failure)
