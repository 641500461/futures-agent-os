"""Frozen historical compiler for the reviewed Aug-Nov2026 SHFE.AG calendar.

This is an explicit historical AG policy, not the shared contract calendar loader.
Other contracts use their own dated calendar data through load_contract_calendar;
this artifact cannot supply another product's hours or holiday rules.

Weekdays and preceding-working-day night ownership come from SHFE rules/hours;
explicit holiday/no-night exceptions come from the2026 holiday page and327notice.
All provenance is acquired NOW; this is retrospective operator compilation, not
an official dated exchange release or contemporaneous historical availability.
"""

from __future__ import annotations
from datetime import UTC, datetime, date, timedelta
import argparse
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
from zoneinfo import ZoneInfo

START = date(2026, 8, 1)
END = date(2026, 11, 13)
HOLIDAYS = {date(2026, 9, d) for d in range(25, 28)} | {date(2026, 10, d) for d in range(1, 8)}
NO_NIGHT = {date(2026, 9, 24), date(2026, 9, 30)}


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def build_calendar(*, acquired_at: datetime, source_ref: str) -> dict:
    if acquired_at.tzinfo is None or not source_ref.strip():
        raise ValueError("EXPLICIT_RESEARCH_PROVENANCE_REQUIRED")
    observed = acquired_at.astimezone(UTC).isoformat()
    event = acquired_at.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
    provenance = {
        "source_ref": source_ref,
        "acquired_at": observed,
        "source_published_at": None,
        "source_revision": "retrospective-official-rule-hours-holiday-compilation-v1;NOT-execution-authority",
    }
    # The extra dates establish the prior trading-day anchor for the first dated occurrence.
    days = []
    day = date(2026, 7, 20)
    while day <= END:
        if day.weekday() < 5 and day not in HOLIDAYS:
            days.append(day)
        day += timedelta(days=1)
    schedules = []
    spill_dates = set()

    def phase(kind, day, start, end, end_day=None):
        return {
            "phase": kind,
            "starts_at": day.isoformat() + "T" + start + ":00+08:00",
            "ends_at": (end_day or day).isoformat() + "T" + end + ":00+08:00",
        }

    for index, day in enumerate(days):
        if day < START:
            continue
        previous = days[index - 1]
        sessions = []
        if previous not in NO_NIGHT:
            next_date = previous + timedelta(days=1)
            spill_dates.add(next_date)
            sessions.append(
                {
                    "name": "NIGHT",
                    "phases": [
                        phase("CALL_AUCTION", previous, "20:55", "21:00"),
                        phase("CONTINUOUS", previous, "21:00", "02:30", next_date),
                    ],
                }
            )
        sessions.append(
            {
                "name": "DAY",
                "phases": [
                    phase("CALL_AUCTION", day, "08:55", "09:00"),
                    phase("CONTINUOUS", day, "09:00", "10:15"),
                    phase("BREAK", day, "10:15", "10:30"),
                    phase("CONTINUOUS", day, "10:30", "11:30"),
                    phase("BREAK", day, "11:30", "13:30"),
                    phase("CONTINUOUS", day, "13:30", "15:00"),
                ],
            }
        )
        schedules.append(
            {
                "variety": "SHFE.AG",
                "trading_date": day.isoformat(),
                "sessions": sessions,
                "event_time": event,
                "version": 1,
                "provenance": provenance,
                "revision_ref": "research-shfe-ag-2026:" + day.isoformat(),
                "adjustment_ref": None,
                "supersedes": [],
            }
        )
    closures = []
    day = START
    while day <= END:
        # Saturday02:00 can be part of Friday NIGHT. Never overlay a full-day
        # weekend closure on an explicitly open early-morning session.
        if day in HOLIDAYS or (day.weekday() >= 5 and day not in spill_dates):
            closures.append(
                {
                    "exchange": "SHFE",
                    "calendar_date": day.isoformat(),
                    "kind": "HOLIDAY" if day in HOLIDAYS else "SPECIAL_CLOSURE",
                    "event_time": event,
                    "version": 1,
                    "provenance": provenance,
                    "revision_ref": "research-shfe-closure:" + day.isoformat(),
                    "supersedes": [],
                }
            )
        day += timedelta(days=1)
    return {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 1,
        "schedules": schedules,
        "closures": closures,
        "reference_events": [],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    records = json.loads(args.source_manifest.read_text())
    sources = {}
    for record in records:
        raw = Path(record["private_path"]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != record["sha256"]:
            raise ValueError("SOURCE_SNAPSHOT_CHANGED")
        text = Text()
        text.feed(raw.decode("utf-8"))
        sources[record["name"]] = "".join(text.parts)
    requirements = {
        "tradingrules": ["每周一至周五"],
        "tradinghours": ["21:00-02:30", "09:00-10:15", "10:30-11:30", "13:30-15:00", "上个工作日"],
        "holiday2026": ["2026", "9月25日", "9月24日", "9月30日", "10月7日"],
        "holidaynotice": ["9月24日", "9月30日", "10月8日"],
    }
    if any(any(term not in sources.get(name, "") for term in terms) for name, terms in requirements.items()):
        raise ValueError("REVIEWED_OFFICIAL_SOURCE_FACT_MISSING")
    now = datetime.now(UTC)
    if any(datetime.fromisoformat(record["acquired_at"]) > now for record in records):
        raise ValueError("FUTURE_SOURCE_SNAPSHOT")
    value = build_calendar(
        acquired_at=now, source_ref="operator-research-calendar:shfe-2026-reviewed-rules-hours-holidays"
    )
    if args.output.exists():
        raise ValueError("APPEND_NEW_RESEARCH_CALENDAR_ONLY")
    args.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    args.output.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    args.output.chmod(0o600)
    print(
        json.dumps(
            {
                "status": "RESEARCH_CALENDAR_CANDIDATE_ONLY",
                "trading_dates": len(value["schedules"]),
                "acquired_at": now.isoformat(),
                "execution_pin_changed": False,
            }
        )
    )


if __name__ == "__main__":
    main()
