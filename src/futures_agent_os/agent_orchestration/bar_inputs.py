"""Point-in-time projection of licensed final trade bars for the candidate generator."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .bar_candidate import MINUTES, Candle, background
from .lh_deterministic_entry import _dt

SELECTION_SCOPE = "EVENT_PHASE_AND_DAILY"


def config(root: str) -> dict[str, Any]:
    """Only the two provider series are needed. No subscription for derived frames."""
    return dict(
        root=root,
        selection_scope=SELECTION_SCOPE,
        primary_duration_seconds=60,
        series=[
            dict(duration_seconds=duration, min_bars=count, max_bars=count)
            for duration, count in ((60, MINUTES), (86400, 12))
        ],
    )


def _series(snapshot, duration, size):
    series = snapshot.get("research_bar_series", {}).get(str(duration))
    if not series or series.get("research_bar_status") != "READY":
        raise ValueError("FINAL_MINUTE_BARS_REQUIRED" if duration == 60 else "PRIOR_DAILY_BARS_REQUIRED")
    scope = series["research_bar_coverage"]
    records = series["research_bars"]
    cutoff = _dt(snapshot["snapshot_at"])
    if (
        series["research_bar_decision_eligible"] is not True
        or "SIMULATION_DECISION" not in series["research_bar_permitted_uses"]
        or series["research_bar_quality"] != "Q2_RESEARCH"
        or series["research_bar_purpose"] != "RESEARCH"
        or series["research_bar_execution_authority"] is not False
        or scope["instrument"] != snapshot["instrument"]
        or scope["duration_seconds"] != duration
        or scope["selection_scope"] != ("EXACT_SOURCE_PHASE" if duration == 60 else "AVAILABLE_HISTORY")
        or _dt(scope["cutoff"]) != cutoff
        or scope["count"] != len(records)
        or not size <= len(records) <= 80
    ):
        raise ValueError("BAR_SOURCE_SCOPE_MISMATCH")
    rows = records[-size:]
    for row in rows:
        start, end = _dt(row["start"]), _dt(row["end"])
        if (
            not start < end <= _dt(row["available_at"]) <= _dt(row["ingested_at"]) <= _dt(row["published_at"]) <= cutoff
            or not row["manifest_sha256"]
            or row["source_ref"] not in series["research_bar_source_refs"]
            or not row["source_ref"].startswith("research-bar:")
            or type(row["id"]) is not int
        ):
            raise ValueError("BAR_NOT_VISIBLE_OR_UNBOUND")
    for a, b in zip(rows, rows[1:]):
        if (
            b["id"] != a["id"] + 1
            or _dt(a["expected_next_start"]) != _dt(b["start"])
            or _dt(a["end"]) > _dt(b["start"])
        ):
            raise ValueError("FINAL_BAR_GAP")
    return rows


def inputs(snapshot, tick):
    if snapshot.get("research_bar_primary_duration_seconds") != 60:
        raise ValueError("FINAL_MINUTE_BARS_REQUIRED")
    minutes = _series(snapshot, 60, MINUTES)
    daily = _series(snapshot, 86400, 12)
    boundary = _dt(snapshot["snapshot_at"]).replace(second=0, microsecond=0)
    start, end = _dt(snapshot["phase_start"]), _dt(snapshot["phase_end"])
    current = snapshot["trading_date"]
    field = snapshot["research_fields"]["ohlcv"]
    if field["value"][-MINUTES:] != minutes or field["sample_times"][-MINUTES:] != [r["end"] for r in minutes]:
        raise ValueError("UNBOUND_MINUTE_BARS")
    for offset, bar in enumerate(minutes):
        expected = boundary - timedelta(minutes=MINUTES - offset)
        if (
            not start <= expected < boundary < end
            or _dt(bar["phase_start"]) != start
            or _dt(bar["phase_end"]) != end
            or bar["trading_date"] != current
            or bar["session"] != snapshot["session"]
            or _dt(bar["start"]) != expected
            or _dt(bar["end"]) != expected + timedelta(minutes=1)
        ):
            raise ValueError("UNALIGNED_FINAL_MINUTES")
    for row, successor in zip(daily, [b["trading_date"] for b in daily[1:]] + [current], strict=True):
        if (
            row["session"] != "TRADING_DAY"
            or row["provider_label_semantics"] != "CST_TRADING_DATE_MIDNIGHT"
            or not row["calendar_revision_ref"]
            or row.get("next_trading_date") != successor
            or not _dt(row["end"]) <= _dt(row["expected_next_start"]) <= _dt(row["available_at"])
            or _dt(row["expected_next_start"]) > start
        ):
            raise ValueError("INCOMPLETE_PRIOR_TRADING_DAYS")
    prior = [(date.fromisoformat(b["trading_date"]), Candle.parse(b)) for b in daily]
    return [Candle.parse(b) for b in minutes], background(date.fromisoformat(current), prior, tick)
