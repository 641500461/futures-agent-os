"""Bounded reviewed dated-session evidence for control restoration."""

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")


def stamp(raw):
    value = raw if isinstance(raw, datetime) else datetime.fromisoformat(raw)
    require(value.utcoffset() is not None, "NAIVE_TIME")
    return value.astimezone(UTC)


def require(value, reason):
    if not value:
        raise ValueError(reason)


def closed_session_proof(attestation, now, *, expected_date, instruments):
    """Only the explicitly reviewed date before the next observed night auction."""
    import hashlib
    import json
    from datetime import timedelta

    local = stamp(now).astimezone(SH)
    require(
        attestation["kind"] == "SESSION_METADATA_ONLY"
        and attestation["execution_readiness"] == "NOT_CERTIFIED"
        and local.date().isoformat() == expected_date
        and stamp(attestation["provider_calendar_acquired_at"]) <= local
        and stamp(attestation.get("provider_metadata_acquired_at", attestation["provider_calendar_acquired_at"]))
        <= local,
        "NO_CURRENT_DATED_ATTESTATION",
    )
    commitments = attestation["product_calendar_commitments"]
    require(
        len(commitments) == len(instruments) and {x["instrument"] for x in commitments} == set(instruments),
        "MISSING_DATED_INSTRUMENT",
    )
    day_ends = []
    next_starts = []
    for item in commitments:
        periods = item["source_periods"]
        digest = hashlib.sha256(json.dumps(periods, sort_keys=True).encode()).hexdigest()
        require(
            item["product_source_ref"]
            == "tqsdk:quote:observed-source-periods-v2:" + digest + ":tqsdk:api:get_trading_calendar"
            and periods["actual_contract"].upper() == item["instrument"]
            and periods["trading_date"] == local.date().isoformat()
            and dict(periods["dated_source"]["rows"])[periods["trading_date"]] is True,
            "UNVERIFIED_PERIOD_CONTENT",
        )
        day_ends.extend(stamp(end) for _, end in periods["day_periods"])
        for start, _ in periods["source_period_templates"]["night"]:
            next_starts.append(datetime.combine(local.date(), time.fromisoformat(start), SH) - timedelta(minutes=5))
    require(day_ends and next_starts and max(day_ends) <= local < min(next_starts), "NOT_IN_VERIFIED_CLOSED_INTERVAL")
    return {
        "kind": "CLOSED_SESSION_CONTROL_RESUME",
        "execution_readiness": "NOT_CERTIFIED",
        "certified_instruments": [],
        "last_day_phase_ended": max(day_ends),
        "night_auction_boundary": min(next_starts),
        "source_metadata": commitments,
        "calendar_acquired_at": attestation["provider_calendar_acquired_at"],
    }
