"""Roll a local weekday-only *simulation* calendar from reviewed templates.

The generated dates are an explicit simulation assumption. Closure records
and manually released schedules take precedence; this is not an exchange
holiday feed or an authorization to trade real orders.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo("Asia/Shanghai")


def roll_simulation_calendar(release: dict[str, Any], *, now: datetime, horizon_days: int = 30) -> dict[str, Any]:
    """Return a new dated release; never edit the supplied operator template."""
    if now.tzinfo is None or not 1 <= horizon_days <= 90:
        raise ValueError("roll requires aware time and a bounded horizon")
    if release.get("schema_version") != "tqsdk-trading-calendar-release-v1":
        raise ValueError("calendar release schema is unsupported")
    schedules = release.get("schedules")
    closures = release.get("closures")
    if not isinstance(schedules, list) or not schedules or not isinstance(closures, list):
        raise ValueError("calendar requires schedules and explicit closures")
    result = deepcopy(release)
    local_now = now.astimezone(SHANGHAI)
    begin = local_now.date()
    templates: dict[str, dict[str, Any]] = {}
    occupied: set[tuple[str, str]] = set()
    for schedule in schedules:
        variety = schedule["variety"]
        trading_date = schedule["trading_date"]
        occupied.add((variety, trading_date))
        if variety not in templates or trading_date > templates[variety]["trading_date"]:
            templates[variety] = schedule
    closed = {(item["exchange"], item["calendar_date"]) for item in closures}
    generated = 0
    for variety, template in sorted(templates.items()):
        exchange = variety.split(".", 1)[0]
        for offset in range(horizon_days + 1):
            target = begin + timedelta(days=offset)
            key = (variety, target.isoformat())
            if target.weekday() >= 5 or (exchange, target.isoformat()) in closed or key in occupied:
                continue
            item = deepcopy(template)
            item["trading_date"] = target.isoformat()
            item["event_time"] = local_now.isoformat()
            item["version"] = int(template["version"]) + 1
            item["revision_ref"] = f"{variety}:{target.isoformat()}:sim-weekday-v1"
            item["supersedes"] = []
            item["provenance"] = {
                "source_ref": "local-simulation:weekday-calendar-assumption-v1",
                "acquired_at": now.isoformat(),
                "source_published_at": now.isoformat(),
                "source_revision": f"template:{template['revision_ref']}",
            }
            retained_sessions: list[dict[str, Any]] = []
            for session in item["sessions"]:
                prior_business_day = target - timedelta(days=3 if target.weekday() == 0 else 1)
                is_night = session["name"].upper() == "NIGHT"
                if is_night and (exchange, prior_business_day.isoformat()) in closed:
                    continue
                anchor = datetime.fromisoformat(session["phases"][0]["starts_at"]).date()
                shifted_anchor = prior_business_day if is_night else target
                for phase in session["phases"]:
                    for field in ("starts_at", "ends_at"):
                        original = datetime.fromisoformat(phase[field])
                        phase_date = shifted_anchor + (original.date() - anchor)
                        shifted = datetime.combine(phase_date, original.timetz()).astimezone(SHANGHAI)
                        phase[field] = shifted.isoformat()
                retained_sessions.append(session)
            item["sessions"] = retained_sessions
            result["schedules"].append(item)
            occupied.add(key)
            generated += 1
    if generated:
        result["release_version"] = int(release["release_version"]) + 1
    return result


__all__ = ["roll_simulation_calendar"]
