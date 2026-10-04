"""Weekday simulation releases retain explicit closures and dated sessions."""

from __future__ import annotations

from datetime import datetime

from futures_agent_os.adapters.tqsdk_calendar_roll import roll_simulation_calendar


def test_roll_weekdays_preserves_template_and_explicit_holiday():
    source = {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 1,
        "closures": [{"exchange": "SHFE", "calendar_date": "2026-09-23"}],
        "reference_events": [],
        "schedules": [
            {
                "variety": "SHFE.AG",
                "trading_date": "2026-09-21",
                "event_time": "2026-09-20T12:00:00+08:00",
                "version": 1,
                "revision_ref": "operator-original",
                "supersedes": [],
                "provenance": {},
                "sessions": [
                    {
                        "name": "NIGHT",
                        "phases": [
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-09-18T21:00:00+08:00",
                                "ends_at": "2026-09-19T02:30:00+08:00",
                            }
                        ],
                    },
                    {
                        "name": "DAY",
                        "phases": [
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-09-21T09:00:00+08:00",
                                "ends_at": "2026-09-21T15:00:00+08:00",
                            }
                        ],
                    },
                ],
            }
        ],
    }
    rolled = roll_simulation_calendar(source, now=datetime.fromisoformat("2026-09-22T10:00:00+08:00"), horizon_days=6)
    assert len(source["schedules"]) == 1
    dates = [item["trading_date"] for item in rolled["schedules"]]
    assert dates == ["2026-09-21", "2026-09-22", "2026-09-24", "2026-09-25", "2026-09-28"]
    assert [session["name"] for session in rolled["schedules"][2]["sessions"]] == ["DAY"]
    friday = rolled["schedules"][-2]
    monday = rolled["schedules"][-1]
    assert friday["sessions"][0]["phases"][0]["starts_at"] == "2026-09-24T21:00:00+08:00"
    assert monday["sessions"][0]["phases"][0]["starts_at"] == "2026-09-25T21:00:00+08:00"
    assert monday["sessions"][0]["phases"][0]["ends_at"] == "2026-09-26T02:30:00+08:00"
    assert monday["provenance"]["source_ref"] == "local-simulation:weekday-calendar-assumption-v1"
    assert (
        roll_simulation_calendar(rolled, now=datetime.fromisoformat("2026-09-22T10:00:00+08:00"), horizon_days=6)
        == rolled
    )
