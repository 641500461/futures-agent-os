"""Read-only fixed-window schedule accounting from retained, redacted evidence.

Only the two named metadata files are loaded at import. schedule_check itself is
pure: no clock, filesystem, account, DB, adapter, control or network operations.
Nominal slots follow main_market_ingress.events' phase-relative 600s buckets;
internal_runtime delays only the first phase slot by 90s before enqueue.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
ROOT = next(parent for parent in Path(__file__).resolve().parents if (parent / "pyproject.toml").is_file())
WORK = Path(__file__).resolve().parent
METADATA_PATH = WORK / "fixtures/provider-metadata.json"
ATTESTATION_PATH = WORK / "fixtures/closed-attestation.json"


def _at(value: datetime | str) -> datetime:
    parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timezone-aware datetime required")
    return parsed.astimezone(TZ)


def _offset(value: str) -> timedelta:
    hour, minute, second = (int(part) for part in value.split(":"))
    return timedelta(hours=hour, minutes=minute, seconds=second)


def _references() -> tuple[dict[str, Any], dict[str, str]]:
    metadata = json.loads(METADATA_PATH.read_text())
    attestation = json.loads(ATTESTATION_PATH.read_text())
    templates = metadata["session_templates"]
    commitments = {row["instrument"]: row["source_periods"] for row in attestation["product_calendar_commitments"]}
    if len(templates) != 10 or set(templates) != set(commitments):
        raise ValueError("exact retained ten-contract session metadata required")
    calendar = dict(metadata["calendar_days"])
    if not all(calendar.get(day) is True for day in ("2026-12-14", "2026-12-15", "2026-12-16")):
        raise ValueError("both fixed observation windows require retained trading calendar days")
    for instrument, template in templates.items():
        source = commitments[instrument]
        source_calendar = dict(source["dated_source"]["rows"])
        if not all(source_calendar.get(day) is True for day in ("2026-12-14", "2026-12-15", "2026-12-16")):
            raise ValueError("attested trading calendar disagrees for fixed windows")
        if source["trading_date"] != "2026-12-15" or source["source_period_templates"] != template:
            raise ValueError("retained actual-contract session metadata disagree")
        base = _at("2026-12-15T00:00:00+08:00")
        expected = [[(base + _offset(a)).isoformat(), (base + _offset(b)).isoformat()] for a, b in template["day"]]
        if source["day_periods"] != expected:
            raise ValueError("attested dated day periods disagree with templates")
    binding = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (METADATA_PATH, ATTESTATION_PATH)}
    return templates, binding


TEMPLATES, SOURCE_BINDING = _references()
METRICS = (
    "nominal_slots",
    "observed_slots",
    "missing_enqueues",
    "open_slot_unobserved",
    "warmup_not_due",
    "duplicate_enqueues",
)


def _policy(at: datetime) -> str:
    return "inside_09_23" if 9 <= at.hour < 23 else "outside_09_23"


def schedule_check(records: list[dict[str, Any]], start: datetime | str, end: datetime | str) -> dict[str, Any]:
    """Audit [start,end) inside either fixed 14-night/15-day or 15-night/16-day window.

    end is the observation cutoff, not a call to the current clock. A missing
    enqueue is final only after its phase-relative slot ends. Open slots and
    first-slot warmup are separate, provisional categories. SCHEDULE policy
    buckets use scheduled_for; SYSTEM buckets use created_at. Neither grants
    permission to trade. Work completion/plan quality is outside this counter.
    """
    left, cutoff = _at(start), _at(end)
    trading_day = None
    for day in ("2026-12-15", "2026-12-16"):
        close = _at(day + "T15:00:00+08:00")
        if close - timedelta(days=1) <= left < cutoff <= close + timedelta(minutes=10):
            trading_day = day
            break
    if trading_day is None:
        raise ValueError("range must lie inside one of the two fixed observation windows")
    day_base = _at(trading_day + "T00:00:00+08:00")
    phases = []
    slots = {}
    for instrument, template in TEMPLATES.items():
        for kind in ("night", "day"):
            base = day_base - timedelta(days=1) if kind == "night" else day_base
            for a, b in template[kind]:
                phase_start, phase_end = base + _offset(a), base + _offset(b)
                phases.append((instrument, phase_start, phase_end))
                due = phase_start
                while due < phase_end:
                    if left <= due < cutoff:
                        eligible = due + timedelta(seconds=90) if due == phase_start else due
                        slots[(instrument, due)] = (eligible, min(due + timedelta(seconds=600), phase_end))
                    due += timedelta(seconds=600)
    by_instrument = {instrument: Counter({metric: 0 for metric in METRICS}) for instrument in sorted(TEMPLATES)}
    buckets = {name: Counter({metric: 0 for metric in METRICS}) for name in ("inside_09_23", "outside_09_23")}
    observed: Counter[tuple[str, datetime]] = Counter()
    schedule = Counter(records=0, unexpected_records=0, repeated_input_rows=0, late_enqueue_records=0)
    system = Counter(records=0, unexpected_records=0, repeated_input_rows=0)
    system_buckets: Counter[str] = Counter(inside_09_23=0, outside_09_23=0)
    enqueue_buckets: Counter[str] = Counter(inside_09_23=0, outside_09_23=0)
    seen = set()
    invalid_rows = 0
    other_origins = 0
    unexpected: list[dict[str, str]] = []
    for index, row in enumerate(records):
        try:
            created, due = _at(row["created_at"]), _at(row["scheduled_for"])
            origin, instrument = row["trigger_origin"], row["instrument"]
        except KeyError, TypeError, ValueError:
            invalid_rows += 1
            continue
        scope_time = due if origin == "SCHEDULE" else created
        if not left <= scope_time < cutoff or created >= cutoff:
            continue
        if origin not in {"SCHEDULE", "SYSTEM"}:
            other_origins += 1
            continue
        section = schedule if origin == "SCHEDULE" else system
        identity = (origin, row.get("run_id", f"missing-id-row-{index}"))
        if identity in seen:
            section["repeated_input_rows"] += 1
            continue
        seen.add(identity)
        section["records"] += 1
        valid_date = row.get("trading_date") == trading_day
        if origin == "SYSTEM":
            system_buckets[_policy(created)] += 1
            if not valid_date or not any(symbol == instrument and a <= due < b for symbol, a, b in phases):
                system["unexpected_records"] += 1
            continue
        enqueue_buckets[_policy(created)] += 1
        key = (instrument, due)
        if not valid_date or key not in slots or created < slots[key][0]:
            schedule["unexpected_records"] += 1
            if len(unexpected) < 8:
                unexpected.append({"instrument": instrument, "scheduled_for": due.isoformat()})
            continue
        if created >= slots[key][1]:
            schedule["late_enqueue_records"] += 1
        observed[key] += 1
    missing_samples: list[dict[str, str]] = []
    for (instrument, due), (eligible, slot_end) in slots.items():
        counts = {metric: 0 for metric in METRICS}
        counts["nominal_slots"] = 1
        count = observed[(instrument, due)]
        if count:
            counts["observed_slots"] = 1
            counts["duplicate_enqueues"] = count - 1
        elif cutoff <= eligible:
            counts["warmup_not_due"] = 1
        elif cutoff < slot_end:
            counts["open_slot_unobserved"] = 1
        else:
            counts["missing_enqueues"] = 1
            if len(missing_samples) < 8:
                missing_samples.append({"instrument": instrument, "scheduled_for": due.isoformat()})
        by_instrument[instrument].update(counts)
        buckets[_policy(due)].update(counts)
    totals = Counter({metric: sum(value[metric] for value in buckets.values()) for metric in METRICS})
    return {
        "window": {
            "start": left.isoformat(),
            "end_exclusive": cutoff.isoformat(),
            "trading_date": trading_day,
            "timezone": "Asia/Shanghai",
        },
        "SCHEDULE": {
            **totals,
            **schedule,
            **{key: dict(value) for key, value in buckets.items()},
            "enqueue_time_policy_counts": dict(enqueue_buckets),
            "missing_samples": missing_samples,
            "unexpected_samples": unexpected,
        },
        "SYSTEM": {**system, "nominal_slots": None, "missing_enqueues": None, **dict(system_buckets)},
        "by_instrument": {key: dict(value) for key, value in by_instrument.items()},
        "invalid_input_rows": invalid_rows,
        "other_origin_records": other_origins,
        "source_binding": dict(SOURCE_BINDING),
        "caveat": "Nominal SCHEDULE slots require a current eligible quote in ingress.events; an unmatched slot alone cannot establish a program fault. SYSTEM is event-driven and has no fixed expected count. Inside 09-23 is a local new-open policy time label, not execution permission. Missing counts concern enqueue evidence, not run completion.",
    }


if __name__ == "__main__":
    # Default CLI reads only the explicitly retained redacted observation file.
    prior = json.loads((WORK / "prior-observe.json").read_text())
    print(json.dumps(schedule_check(prior["records"], prior["range_start"], prior["observed_before"]), indent=2))
