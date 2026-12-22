"""Maintenance-only paired evidence; this module has no command, SQL or order port."""

from datetime import datetime, UTC, time, date
from decimal import Decimal
import re
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
SYMBOLS = {"DCE.LH2701", "DCE.I2701"}


def stamp(raw):
    value = raw if isinstance(raw, datetime) else datetime.fromisoformat(raw)
    require(value.utcoffset() is not None, "NAIVE_TIME")
    return value.astimezone(UTC)


def require(value, reason):
    if not value:
        raise ValueError(reason)


def validate_pair(reply, *, pid, account_id, scope, config_version, process_started, now, lh_rule_sha256):
    now = stamp(now)
    cutoff = stamp(reply["cutoff"])
    require(
        reply["schema"] == "pilot-current-q4/1"
        and reply["kind"] == "MAINTENANCE_READ_ONLY"
        and reply["execution_authority"] is False,
        "NOT_RUNTIME_MAINTENANCE_PROOF",
    )
    require(
        reply["pid"] == pid
        and reply["scope"] == scope
        and reply["account_id"] == f"simulation_account_{account_id}"
        and reply["config_version"] == config_version,
        "WRONG_RUNTIME_IDENTITY",
    )
    require(
        stamp(process_started) <= cutoff <= now and (now - cutoff).total_seconds() <= 30, "WRONG_MATERIALIZATION_TIME"
    )
    rows = reply["sources"]
    local = now.astimezone(SH)
    clock = local.time()
    night = time(21) <= clock < time(23)
    require(time(9) <= clock < time(15) or night, "NO_OBSERVATION_SESSION")
    expected = {"DCE.I2701"} if night else SYMBOLS
    require(
        len(rows) == len(expected) and {r["instrument"] for r in rows} == expected,
        "ALL_CURRENT_ACTIVE_SOURCES_REQUIRED",
    )
    exclusions = reply["not_applicable"]
    if night:
        require(len(exclusions) == 1, "LH_NIGHT_EXCLUSION_UNPROVEN")
        excluded = exclusions[0]
        require(
            excluded["instrument"] == "DCE.LH2701"
            and excluded["reason"] == "NOT_APPLICABLE_NO_SCHEDULED_NIGHT_SESSION"
            and excluded["trading_date"] == rows[0]["trading_date"]
            and excluded["rule_sha256"] == lh_rule_sha256
            and excluded["rule_version"] == 1
            and excluded["periods"]
            and all("09:00:00" <= a < b <= "15:00:00" for a, b in excluded["periods"]),
            "LH_NIGHT_EXCLUSION_UNPROVEN",
        )
    else:
        require(not exclusions, "EXCLUSION_NOT_ALLOWED_DURING_DAY")
    phases = []
    for row in rows:
        phase_start, phase_end = stamp(row["phase_start"]), stamp(row["phase_end"])
        require(
            phase_start <= cutoff <= now < phase_end
            and row["session"].startswith("provider-observed-night-" if night else "provider-day-")
            and row["calendar_source_ref"].startswith("tqsdk:quote:observed-source-periods-v2:")
            and row["calendar_source_ref"].endswith(":tqsdk:api:get_trading_calendar")
            and (
                date.fromisoformat(row["trading_date"]) > local.date()
                if night
                else row["trading_date"] == local.date().isoformat()
            ),
            "ACTUAL_CURRENT_PHASE_REQUIRED",
        )
        phases.append((row["trading_date"], phase_start, phase_end))
        event, available, ingested, asof = [
            stamp(row[k]) for k in ("event_time", "available_time", "ingested_at", "as_of")
        ]
        require(
            phase_start <= event <= available <= ingested <= asof <= cutoff
            and stamp(process_started) <= ingested
            and (now - event).total_seconds() <= 30,
            "STALE_OR_INVALID_LINEAGE",
        )
        require(
            row["quality"] == "Q4_EXECUTION"
            and row["source_ref"] == "tqsdk:quote:v1"
            and row["snapshot_id"].startswith("market_snapshot_")
            and all(re.fullmatch("[0-9a-f]{64}", row[k]) for k in ("snapshot_sha256", "observation_sha256")),
            "Q4_SOURCE_ID_REQUIRED",
        )
        bid, ask, bs, qs = [Decimal(row[k]) for k in ("bid", "ask", "bid_size", "ask_size")]
        require(
            all(v.is_finite() and v > 0 for v in (bid, ask, bs, qs))
            and bid <= ask
            and all(v == v.to_integral_value() for v in (bs, qs)),
            "INVALID_QUOTE",
        )
    require(len(set(phases)) == 1, "DIFFERENT_SIMULTANEOUS_PHASE")
    return {"trading_date": phases[0][0], "phase_end": phases[0][2], "observed_at": now, "proof": reply}

