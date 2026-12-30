"""Bounded exact-contract real bars: grant -> immutable Q2 files -> committed publication.

Historical bar time is never its local availability. No order API, execution
quality, strategy qualification or live installation is provided here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

from futures_agent_os.reference_market_data import (
    BarInterval,
    BarStatus,
    DataQualityLevel,
    DatasetLayer,
    DatasetManifest,
    DatasetRecordRef,
    Instrument,
    LicenseTerms,
    LocalFileDataStore,
    MarketObservation,
    ObservationKind,
    PointInTimeRecord,
    QualityReport,
    ReferenceProvenance,
    RevisionInfo,
    SessionPhase,
    SourceProvenance,
    SourceTrust,
    StoredDataset,
    TimeCoverage,
    TradingCalendar,
    TradingDateService,
    dataset_manifest_sha256,
    sha256_digest,
)
from futures_agent_os.shared_kernel import (
    EntityId,
    Failure,
    Price,
    Quantity,
    RecordedAt,
    SchemaVersion,
    ShanghaiTimestamp,
)

SOURCE = "tqsdk:kline:v1"
FIELDS = frozenset({"datetime", "id", "open", "high", "low", "close", "volume", "open_oi", "close_oi"})


def aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("AWARE_TIME_REQUIRED")
    return value.astimezone(UTC)


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def validate_grant(grant: Mapping[str, Any], now: datetime, *, instrument: str | None = None) -> str:
    """An explicit reviewed source-use record, never inferred from API access."""
    required = {
        "schema_version",
        "source_ref",
        "instrument",
        "allowed_uses",
        "fields",
        "environment",
        "redistribution_allowed",
        "recorded_at",
        "effective_until",
        "source_use_evidence_ref",
        "source_use_evidence_sha256",
        "account_entitlement_ref",
        "account_entitlement_sha256",
        "operator_evidence_ref",
    }
    if set(grant) != required or grant["schema_version"] != "tqsdk-research-bar-grant/1":
        raise ValueError("EXACT_BAR_SOURCE_GRANT_REQUIRED")
    from .tqsdk_instrument_config import parse_instrument

    target = parse_instrument(grant["instrument"]).reference_id
    if (
        grant["source_ref"] != SOURCE
        or (instrument is not None and target != instrument)
        or not {"RESEARCH", "LOCAL_RAW_RETENTION"}.issubset(set(grant["allowed_uses"]))
        or not set(grant["allowed_uses"]).issubset(
            {"RESEARCH", "LOCAL_RAW_RETENTION", "SIMULATION_DECISION", "BACKTEST"}
        )
        or set(grant["fields"]) != FIELDS
        or grant["environment"] != "LOCAL_ONLY"
        or grant["redistribution_allowed"] is not False
    ):
        raise ValueError("BAR_RESEARCH_LOCAL_ONLY_SCOPE_REQUIRED")
    for key in ("source_use_evidence_ref", "account_entitlement_ref", "operator_evidence_ref"):
        if not isinstance(grant[key], str) or not grant[key].strip():
            raise ValueError("BAR_SOURCE_EVIDENCE_REQUIRED")
    for key in ("source_use_evidence_sha256", "account_entitlement_sha256"):
        value = grant[key]
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("BAR_SOURCE_EVIDENCE_DIGEST_REQUIRED")
    if (
        not RecordedAt.parse(grant["recorded_at"]).value
        <= aware(now)
        < RecordedAt.parse(grant["effective_until"]).value
    ):
        raise ValueError("BAR_SOURCE_GRANT_NOT_EFFECTIVE")
    return _digest(dict(grant))


def number(value: object, *, whole: bool = False) -> Decimal:
    if value is None or isinstance(value, bool):
        raise ValueError("BAR_NUMBER_MISSING")
    try:
        result = Decimal(str(value))
    except InvalidOperation, ValueError:
        raise ValueError("BAR_NUMBER_INVALID") from None
    if not result.is_finite() or result < 0 or (whole and result != result.to_integral_value()):
        raise ValueError("BAR_NUMBER_INVALID")
    return result


def normalize_bars(
    rows: Sequence[Mapping[str, object]],
    *,
    instrument: Instrument,
    tick: Price,
    calendar: TradingCalendar,
    acquired_at: datetime,
    duration_seconds: int,
) -> list[dict[str, Any]]:
    """Only a subsequent provider row closes a bar; the newest row is never FINAL."""
    acquired_at = aware(acquired_at)
    if type(duration_seconds) is not int:
        raise ValueError("EXPLICIT_INTEGER_BAR_CADENCE_REQUIRED")
    if duration_seconds == 86400:
        return normalize_daily_bars(rows, instrument=instrument, tick=tick, calendar=calendar, acquired_at=acquired_at)
    if not (60 <= duration_seconds <= 3600 and duration_seconds % 60 == 0):
        raise ValueError("EXACT_MINUTE_BAR_REQUIRED")
    if not 2 <= len(rows) <= 1000 or Decimal(str(tick.amount)) <= 0:
        raise ValueError("BOUNDED_BAR_ROWS_REQUIRED")
    ids = [int(number(row.get("id"), whole=True)) for row in rows]
    nanos = [int(number(row.get("datetime"), whole=True)) for row in rows]
    if (
        any(x <= 0 for x in nanos)
        or any(b <= a for a, b in zip(ids, ids[1:]))
        or any(b <= a for a, b in zip(nanos, nanos[1:]))
    ):
        raise ValueError("BAR_SEQUENCE_CONFLICT")
    service = TradingDateService(calendar)
    normalized = []
    for index, row in enumerate(rows[:-1]):
        start = datetime.fromtimestamp(nanos[index] // 1_000_000_000, UTC) + timedelta(
            microseconds=(nanos[index] % 1_000_000_000) // 1000
        )
        end = start + timedelta(seconds=duration_seconds)
        successor = datetime.fromtimestamp(nanos[index + 1] // 1_000_000_000, UTC)
        if end > acquired_at or successor > acquired_at or successor < end:
            raise ValueError("BAR_NOT_CLOSED")
        begin_resolution = service.resolve(
            instrument.variety,
            ShanghaiTimestamp.from_datetime(start.astimezone(ZoneInfo("Asia/Shanghai"))),
            RecordedAt.from_datetime(acquired_at),
        )
        end_resolution = service.resolve(
            instrument.variety,
            ShanghaiTimestamp.from_datetime((end - timedelta(microseconds=1)).astimezone(ZoneInfo("Asia/Shanghai"))),
            RecordedAt.from_datetime(acquired_at),
        )
        if (
            isinstance(begin_resolution, Failure)
            or isinstance(end_resolution, Failure)
            or begin_resolution.phase is not SessionPhase.CONTINUOUS
            or end_resolution.phase is not SessionPhase.CONTINUOUS
            or begin_resolution.trading_date != end_resolution.trading_date
            or begin_resolution.session_name != end_resolution.session_name
        ):
            raise ValueError("BAR_OUTSIDE_EXACT_CONTINUOUS_SESSION")
        phase = begin_resolution.schedule.matching_phase(
            ShanghaiTimestamp.from_datetime(start.astimezone(ZoneInfo("Asia/Shanghai")))
        )
        assert phase is not None
        phase_start, phase_end = phase[1].starts_at.value.astimezone(UTC), phase[1].ends_at.value.astimezone(UTC)
        if not phase_start <= start < end <= phase_end or (start - phase_start).total_seconds() % duration_seconds:
            raise ValueError("BAR_SESSION_ALIGNMENT_REQUIRED")
        values = {
            key: number(row.get(key), whole=key in {"volume", "open_oi", "close_oi"})
            for key in FIELDS - {"id", "datetime"}
        }
        if (
            any(values[key] <= 0 or values[key] % Decimal(str(tick.amount)) for key in ("open", "high", "low", "close"))
            or not values["low"]
            <= min(values["open"], values["close"])
            <= max(values["open"], values["close"])
            <= values["high"]
        ):
            raise ValueError("BAR_OHLC_TICK_INVALID")
        normalized.append(
            {
                "id": ids[index],
                "datetime": nanos[index],
                "start": start.isoformat(),
                "end": end.isoformat(),
                "trading_date": str(begin_resolution.trading_date.value),
                "session": begin_resolution.session_name,
                "phase_start": phase_start.isoformat(),
                "phase_end": phase_end.isoformat(),
                "expected_next_start": _expected_next_start(calendar, instrument, end, phase_end, acquired_at),
                **{key: str(value) for key, value in values.items()},
            }
        )
    _check_gaps(normalized)
    return normalized


def _daily_values(row: Mapping[str, object], tick: Price) -> dict[str, str]:
    values = {
        key: number(row.get(key), whole=key in {"volume", "open_oi", "close_oi"}) for key in FIELDS - {"id", "datetime"}
    }
    if (
        any(values[key] <= 0 or values[key] % Decimal(str(tick.amount)) for key in ("open", "high", "low", "close"))
        or not values["low"]
        <= min(values["open"], values["close"])
        <= max(values["open"], values["close"])
        <= values["high"]
    ):
        raise ValueError("BAR_OHLC_TICK_INVALID")
    return {key: str(value) for key, value in values.items()}


def normalize_daily_bars(
    rows: Sequence[Mapping[str, object]],
    *,
    instrument: Instrument,
    tick: Price,
    calendar: TradingCalendar,
    acquired_at: datetime,
) -> list[dict[str, Any]]:
    """Native Tq daily labels are CST trading-date midnight, not a 24h interval.

    Verified against the preserved actual six-row SDK3.10.2 label inspection.
    Finality uses complete calendar trading-day end and successor actual session
    start, which may precede the successor's midnight label during the night.
    """
    acquired_at = aware(acquired_at)
    if not 2 <= len(rows) <= 1000 or Decimal(str(tick.amount)) <= 0:
        raise ValueError("EXACT_BOUNDED_DAILY_BARS_REQUIRED")
    ids = [int(number(row.get("id"), whole=True)) for row in rows]
    nanos = [int(number(row.get("datetime"), whole=True)) for row in rows]
    if any(b != a + 1 for a, b in zip(ids, ids[1:])) or any(b <= a for a, b in zip(nanos, nanos[1:])):
        raise ValueError("DAILY_SOURCE_SEQUENCE_GAP_OR_CONFLICT")
    service = TradingDateService(calendar)
    days: dict[str, dict[str, Any]] = {}
    for schedule in calendar.schedules:
        if schedule.variety != instrument.variety or not schedule.provenance.is_visible_at(
            RecordedAt.from_datetime(acquired_at)
        ):
            continue
        phases = [
            phase for session in schedule.sessions for phase in session.phases if phase.phase is SessionPhase.CONTINUOUS
        ]
        if not phases:
            continue
        first = min(phases, key=lambda phase: phase.starts_at.value)
        last = max(phases, key=lambda phase: phase.ends_at.value)
        begin = service.resolve(instrument.variety, first.starts_at, RecordedAt.from_datetime(acquired_at))
        finish = service.resolve(
            instrument.variety,
            ShanghaiTimestamp.from_datetime((last.ends_at.value - timedelta(microseconds=1))),
            RecordedAt.from_datetime(acquired_at),
        )
        if (
            isinstance(begin, Failure)
            or isinstance(finish, Failure)
            or begin.schedule.revision_id != schedule.revision_id
            or finish.schedule.revision_id != schedule.revision_id
        ):
            continue
        label = str(schedule.trading_date.value)
        if label in days:
            raise ValueError("DAILY_CALENDAR_CONFLICT")
        days[label] = {
            "start": first.starts_at.value.astimezone(UTC),
            "end": last.ends_at.value.astimezone(UTC),
            "revision_ref": str(schedule.revision_id),
        }
    ordered = sorted(days)
    mapped = []
    for nano in nanos:
        label_time = datetime.fromtimestamp(nano // 1_000_000_000, UTC).astimezone(ZoneInfo("Asia/Shanghai"))
        if nano <= 0 or nano % 1_000_000_000 or label_time.time().isoformat() != "00:00:00":
            raise ValueError("DAILY_PROVIDER_LABEL_SEMANTICS_UNKNOWN")
        day_key = label_time.date().isoformat()
        if day_key not in days:
            raise ValueError("DAILY_DATED_CALENDAR_MISSING")
        if days[day_key]["start"] > acquired_at:
            raise ValueError("DAILY_SUCCESSOR_SESSION_NOT_STARTED")
        mapped.append(day_key)
    if any(ordered.index(b) != ordered.index(a) + 1 for a, b in zip(mapped, mapped[1:])):
        raise ValueError("DAILY_CALENDAR_TRADING_DAY_GAP")
    result = []
    for index, row in enumerate(rows[:-1]):
        day = days[mapped[index]]
        successor = days[mapped[index + 1]]
        if day["end"] > acquired_at or successor["start"] < day["end"] or successor["start"] > acquired_at:
            raise ValueError("DAILY_BAR_NOT_CLOSED")
        result.append(
            {
                "id": ids[index],
                "datetime": nanos[index],
                "provider_label_ns": str(row["datetime"]),
                "provider_label_semantics": "CST_TRADING_DATE_MIDNIGHT",
                "start": day["start"].isoformat(),
                "end": day["end"].isoformat(),
                "trading_date": mapped[index],
                "session": "TRADING_DAY",
                "phase_start": day["start"].isoformat(),
                "phase_end": day["end"].isoformat(),
                "expected_next_start": successor["start"].isoformat(),
                "next_trading_date": mapped[index + 1],
                "calendar_revision_ref": day["revision_ref"],
                **_daily_values(row, tick),
            }
        )
    _check_gaps(result)
    return result


def _expected_next_start(
    calendar: TradingCalendar, instrument: Instrument, end: datetime, phase_end: datetime, as_of: datetime
) -> str | None:
    if end < phase_end:
        return end.isoformat()
    service = TradingDateService(calendar)
    candidates = []
    for schedule in calendar.schedules:
        if schedule.variety != instrument.variety:
            continue
        for session in schedule.sessions:
            for phase in session.phases:
                start = phase.starts_at.value.astimezone(UTC)
                if phase.phase is not SessionPhase.CONTINUOUS or start < end:
                    continue
                resolved = service.resolve(instrument.variety, phase.starts_at, RecordedAt.from_datetime(as_of))
                if (
                    not isinstance(resolved, Failure)
                    and resolved.phase is SessionPhase.CONTINUOUS
                    and resolved.schedule.revision_id == schedule.revision_id
                ):
                    candidates.append(start)
    if not candidates:
        return None
    next_start = min(candidates)
    # Missing dated schedules/closures cannot be interpreted as an exchange holiday.
    day = end.astimezone(ZoneInfo("Asia/Shanghai")).date()
    last = next_start.astimezone(ZoneInfo("Asia/Shanghai")).date()
    while day <= last:
        covered = any(
            s.variety == instrument.variety
            and s.provenance.is_visible_at(RecordedAt.from_datetime(as_of))
            and s.touches_calendar_date(day)
            for s in calendar.schedules
        )
        closed = any(
            c.exchange is instrument.exchange
            and c.calendar_date == day
            and c.provenance.is_visible_at(RecordedAt.from_datetime(as_of))
            for c in calendar.closures
        )
        if not covered and not closed:
            return None
        day += timedelta(days=1)
    return next_start.isoformat()


def _check_gaps(bars: Sequence[Mapping[str, Any]]) -> None:
    for left, right in zip(bars, bars[1:]):
        if left["expected_next_start"] != right["start"]:
            raise ValueError("BAR_GAP_NEED_MORE_DATA")


def store_research_bars(
    rows: Sequence[Mapping[str, object]],
    *,
    instrument: Instrument,
    tick: Price,
    reference_ref: str,
    calendar: TradingCalendar,
    grant: Mapping[str, Any],
    root: Path,
    acquired_at: datetime,
    ingested_at: datetime,
    duration_seconds: int = 60,
    calendar_source_sha256: str | None = None,
) -> DatasetManifest:
    grant_hash = validate_grant(grant, acquired_at, instrument=instrument.reference_id)
    validate_grant(grant, ingested_at, instrument=instrument.reference_id)
    acquired_at, ingested_at = aware(acquired_at), aware(ingested_at)
    if acquired_at > ingested_at or not reference_ref.strip():
        raise ValueError("BAR_REFERENCE_OR_INGESTION_INVALID")
    bars = normalize_bars(
        rows,
        instrument=instrument,
        tick=tick,
        calendar=calendar,
        acquired_at=acquired_at,
        duration_seconds=duration_seconds,
    )
    acquired, ingested = RecordedAt.from_datetime(acquired_at), RecordedAt.from_datetime(ingested_at)
    # Raw source values remain strings/integers; binary floats never become domain Price/Quantity.
    raw = _canonical(
        {
            "source_ref": SOURCE,
            "instrument": instrument.reference_id,
            "duration_seconds": duration_seconds,
            "acquired_at": acquired_at.isoformat(),
            "rows": [{k: str(row.get(k)) for k in sorted(FIELDS)} for row in rows],
        }
    ).encode()
    payload = {
        "schema_version": "tqsdk-research-bars/2",
        "source_ref": SOURCE,
        "instrument": instrument.reference_id,
        "duration_seconds": duration_seconds,
        "duration_semantics": "EXPLICIT_TRADING_DAY_CALENDAR_SPAN"
        if duration_seconds == 86400
        else "CONTINUOUS_PHASE_SECONDS",
        "grant": dict(grant),
        "grant_sha256": grant_hash,
        "reference_ref": reference_ref,
        "tick": {"amount": str(tick.amount), "currency": tick.currency, "unit": tick.unit, "scale": tick.scale},
        "calendar_ref": str(calendar.calendar_id),
        "calendar_sha256": calendar.expected_content_sha256,
        "calendar_source_sha256": calendar_source_sha256,
        "acquired_at": acquired_at.isoformat(),
        "ingested_at": ingested_at.isoformat(),
        "bars": bars,
        "omitted_newest_provider_row": True,
        "purpose": "RESEARCH",
        "execution_authority": False,
    }
    content = _canonical(payload).encode()
    coverage = TimeCoverage(RecordedAt.parse(bars[0]["start"]), RecordedAt.parse(bars[-1]["end"]))
    rights = LicenseTerms(
        "TQSDK_EXPLICIT_BAR_SOURCE_USE_RECORD",
        ",".join(sorted(grant["allowed_uses"])),
        "GRANT_SCOPED",
        "NO_REDISTRIBUTION",
        "LOCAL_ONLY",
    )
    from .tqsdk_instrument_config import sdk_symbol

    provenance = SourceProvenance(
        SOURCE, "tqsdk://kline/" + sdk_symbol(instrument.reference_id), acquired, None, grant_hash
    )

    def manifest(data: bytes, layer: DatasetLayer, upstream: tuple[EntityId, ...] = ()) -> DatasetManifest:
        return DatasetManifest(
            EntityId.deterministic(
                "dataset", f"{layer}:bar-schema-2:{sha256_digest(data)}:{grant_hash}:{ingested_at.isoformat()}"
            ),
            layer,
            "local://tqsdk/research-bars/" + sha256_digest(data),
            sha256_digest(data),
            "tqsdk_research_bars_raw" if layer is DatasetLayer.RAW else "tqsdk_research_bars_pit",
            SchemaVersion(1, 0),
            TimeCoverage(coverage.start, acquired) if layer is DatasetLayer.RAW else coverage,
            (instrument.reference_id,),
            provenance,
            rights,
            ingested,
            ingested,
            QualityReport(
                DataQualityLevel.Q2_RESEARCH,
                "Provider serial including newest unfinalized row; no closed-row claim"
                if layer is DatasetLayer.RAW
                else "Closed source bars; no decision/execution qualification",
                ingested,
            ),
            RevisionInfo(1, "immutable acquisition; later acquisitions retain earlier rows", ingested),
            upstream_manifest_ids=upstream,
        )

    raw_manifest = manifest(raw, DatasetLayer.RAW)
    normalized_manifest = manifest(content, DatasetLayer.NORMALIZED_PIT, (raw_manifest.dataset_id,))
    normalized_manifest.validate_point_in_time(
        tuple(PointInTimeRecord(RecordedAt.parse(row["end"]), acquired, row) for row in bars)
    )
    # Exercise typed canonical BAR invariants before any file write.
    for index, row in enumerate(bars):
        MarketObservation(
            EntityId.deterministic("market_observation", f"{normalized_manifest.dataset_id}:{index}"),
            instrument,
            ObservationKind.BAR,
            RecordedAt.parse(row["end"]),
            acquired,
            ingested,
            ReferenceProvenance(SOURCE, acquired, None, str(row["id"])),
            SourceTrust.PRIMARY,
            SchemaVersion(1, 0),
            row["id"],
            DatasetRecordRef(normalized_manifest.dataset_id, f"record:{index}", _digest(row)),
            open_price=Price(row["open"], tick.currency, tick.unit, tick.scale),
            high_price=Price(row["high"], tick.currency, tick.unit, tick.scale),
            low_price=Price(row["low"], tick.currency, tick.unit, tick.scale),
            close_price=Price(row["close"], tick.currency, tick.unit, tick.scale),
            volume=Quantity(row["volume"], "lot", 0),
            open_interest=Quantity(row["close_oi"], "lot", 0),
            bar_interval=BarInterval(
                "TRADING_DAY" if duration_seconds == 86400 else f"{duration_seconds}s",
                timedelta(seconds=duration_seconds),
            ),
            bar_status=BarStatus.FINAL,
        )
    LocalFileDataStore(root, DatasetLayer.RAW).put(StoredDataset(raw_manifest, raw))
    LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).put(StoredDataset(normalized_manifest, content))
    return normalized_manifest


def publish_research_bars(connection: Connection, root: Path, manifest: DatasetManifest) -> None:
    """Caller commits after files exist. INSERT-only; retries cannot refresh availability."""
    stored = LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(manifest.dataset_id)
    if dataset_manifest_sha256(stored.manifest) != dataset_manifest_sha256(manifest):
        raise ValueError("BAR_MANIFEST_MISMATCH")
    payload = json.loads(stored.content)
    db_now = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    from .tqsdk_instrument_config import parse_instrument

    instrument = parse_instrument(payload["instrument"])
    if payload.get("schema_version") not in {
        "tqsdk-research-bars/1",
        "tqsdk-research-bars/2",
    } or manifest.instrument_universe != (instrument.reference_id,):
        raise ValueError("BAR_MANIFEST_INSTRUMENT_MISMATCH")
    if validate_grant(payload["grant"], db_now, instrument=instrument.reference_id) != payload["grant_sha256"]:
        raise ValueError("BAR_GRANT_DIGEST_MISMATCH")
    raw = LocalFileDataStore(root, DatasetLayer.RAW).get(manifest.upstream_manifest_ids[0])
    if raw.manifest.instrument_universe != (instrument.reference_id,):
        raise ValueError("BAR_RAW_INSTRUMENT_MISMATCH")
    validate_grant(payload["grant"], manifest.ingested_at.value, instrument=instrument.reference_id)
    params = {
        "id": manifest.dataset_id.value,
        "instrument": instrument.reference_id,
        "source": SOURCE,
        "grant": payload["grant_sha256"],
        "manifest": dataset_manifest_sha256(manifest),
        "content": manifest.content_hash,
        "acquired": manifest.provenance.acquired_at.value,
        "ingested": manifest.ingested_at.value,
        "metadata": _canonical(
            {"duration_seconds": payload["duration_seconds"], "raw_dataset_id": str(raw.manifest.dataset_id)}
        ),
    }
    connection.execute(
        text("""INSERT INTO fao.research_bar_publication
      (dataset_id,instrument,source_ref,purpose,grant_sha256,manifest_sha256,content_hash,acquired_at,ingested_at,metadata)
      VALUES(:id,:instrument,:source,'RESEARCH',:grant,:manifest,:content,:acquired,:ingested,CAST(:metadata AS jsonb))
      ON CONFLICT(dataset_id) DO NOTHING"""),
        params,
    )
    row = (
        connection.execute(
            text("SELECT * FROM fao.research_bar_publication WHERE dataset_id=:id"), {"id": params["id"]}
        )
        .mappings()
        .one()
    )
    if any(
        row[key] != expected
        for key, expected in {
            "instrument": instrument.reference_id,
            "source_ref": SOURCE,
            "purpose": "RESEARCH",
            "grant_sha256": params["grant"],
            "manifest_sha256": params["manifest"],
            "content_hash": params["content"],
            "acquired_at": params["acquired"],
            "ingested_at": params["ingested"],
            "metadata": json.loads(params["metadata"]),
        }.items()
    ):
        raise ValueError("BAR_PUBLICATION_CONFLICT")


def read_research_bars(
    connection: Connection,
    root: Path,
    *,
    instrument: str,
    as_of: datetime,
    duration_seconds: int = 60,
    min_bars: int = 20,
    max_bars: int = 200,
    phase_start: datetime | None = None,
    phase_end: datetime | None = None,
) -> dict[str, Any]:
    """Must receive SourceQuoteReader's existing RR connection and cutoff."""
    from .tqsdk_instrument_config import parse_instrument

    parse_instrument(instrument)
    cutoff = aware(as_of)
    if (phase_start is None) != (phase_end is None):
        raise ValueError("EXACT_PHASE_PAIR_REQUIRED")
    if phase_start is not None and phase_end is not None:
        phase_start, phase_end = aware(phase_start), aware(phase_end)
        if phase_start >= phase_end:
            raise ValueError("EXACT_PHASE_INTERVAL_REQUIRED")
    if (
        type(duration_seconds) is not int
        or not (duration_seconds == 86400 or (60 <= duration_seconds <= 3600 and duration_seconds % 60 == 0))
        or not 2 <= min_bars <= max_bars <= 1000
    ):
        raise ValueError("BOUNDED_EXACT_BAR_PROJECTION_REQUIRED")
    isolation = connection.execute(text("SHOW transaction_isolation")).scalar_one()
    readonly = connection.execute(text("SHOW transaction_read_only")).scalar_one()
    if isolation != "repeatable read" or readonly != "on":
        raise ValueError("BAR_PROJECTION_REQUIRES_SAME_RR_READ_ONLY")
    publications = (
        connection.execute(
            text("""SELECT * FROM fao.research_bar_publication
      WHERE instrument=:instrument AND source_ref=:source AND purpose='RESEARCH'
      AND acquired_at<=:cutoff AND ingested_at<=:cutoff AND published_at<=:cutoff
      AND (metadata->>'duration_seconds')::integer=:duration
      AND (CAST(:phase_start AS timestamptz) IS NULL OR acquired_at>=:phase_start)
      ORDER BY acquired_at DESC,ingested_at DESC,published_at DESC,dataset_id DESC LIMIT 20"""),
            {
                "instrument": instrument,
                "source": SOURCE,
                "cutoff": cutoff,
                "duration": duration_seconds,
                # A publication acquired before this phase cannot contain its closed bars.
                # Exclude it before the batch limit and immutable-file/grant validation.
                "phase_start": phase_start,
            },
        )
        .mappings()
        .all()
    )
    selected: dict[str, dict[str, Any]] = {}
    refs = []
    corrections = []
    permitted_uses: set[str] | None = None
    for publication in reversed(publications):
        dataset = LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT).get(
            EntityId("dataset", publication["dataset_id"])
        )
        if (
            dataset_manifest_sha256(dataset.manifest) != publication["manifest_sha256"]
            or dataset.manifest.content_hash != publication["content_hash"]
        ):
            raise ValueError("BAR_PUBLICATION_MANIFEST_MISMATCH")
        payload = json.loads(dataset.content)
        if (
            payload.get("schema_version") not in {"tqsdk-research-bars/1", "tqsdk-research-bars/2"}
            or dataset.manifest.instrument_universe != (instrument,)
            or payload["instrument"] != instrument
            or payload["duration_seconds"] != duration_seconds
            or validate_grant(payload["grant"], cutoff, instrument=instrument) != publication["grant_sha256"]
            or RecordedAt.parse(payload["acquired_at"]).value > cutoff
            or RecordedAt.parse(payload["ingested_at"]).value > cutoff
        ):
            raise ValueError("BAR_PUBLICATION_SCOPE_OR_AVAILABILITY_MISMATCH")
        eligible_rows = payload["bars"]
        if phase_start is not None and phase_end is not None:
            eligible_rows = [
                row
                for row in eligible_rows
                if RecordedAt.parse(row["phase_start"]).value == phase_start
                and RecordedAt.parse(row["phase_end"]).value == phase_end
                and RecordedAt.parse(row["start"]).value >= phase_start
                and RecordedAt.parse(row["end"]).value <= phase_end
            ]
            if not eligible_rows:
                continue
        uses = set(payload["grant"]["allowed_uses"])
        permitted_uses = uses if permitted_uses is None else permitted_uses & uses
        source_ref = "research-bar:" + str(dataset.manifest.dataset_id)
        refs.append(source_ref)
        for row in eligible_rows:
            if RecordedAt.parse(row["end"]).value > cutoff:
                raise ValueError("BAR_FUTURE_EVENT")
            item = {
                **row,
                "available_at": payload["acquired_at"],
                "ingested_at": payload["ingested_at"],
                "published_at": publication["published_at"].isoformat(),
                "source_ref": source_ref,
                "manifest_sha256": publication["manifest_sha256"],
            }
            previous = selected.get(row["start"])
            if previous and any(previous[k] != item[k] for k in FIELDS - {"datetime"}):
                if previous["available_at"] == item["available_at"]:
                    raise ValueError("BAR_SAME_AVAILABILITY_REVISION_CONFLICT")
                corrections.append(
                    {"start": row["start"], "prior_source_ref": previous["source_ref"], "source_ref": source_ref}
                )
            selected[row["start"]] = item
    bars = sorted(selected.values(), key=lambda row: row["start"])[-max_bars:]
    _check_gaps(bars)
    return {
        "research_bars": bars,
        "research_bar_permitted_uses": sorted(permitted_uses or set()),
        "research_bar_decision_eligible": len(bars) >= min_bars and "SIMULATION_DECISION" in (permitted_uses or set()),
        "research_bar_source_refs": refs,
        "research_bar_status": "READY" if len(bars) >= min_bars else "NEED_MORE_DATA",
        "research_bar_coverage": {
            "instrument": instrument,
            "duration_seconds": duration_seconds,
            "count": len(bars),
            "required": min_bars,
            "cutoff": cutoff.isoformat(),
            "phase_start": phase_start.isoformat() if phase_start else None,
            "phase_end": phase_end.isoformat() if phase_end else None,
            "selection_scope": "EXACT_SOURCE_PHASE" if phase_start else "AVAILABLE_HISTORY",
            "latest_end": bars[-1]["end"] if bars else None,
            "age_seconds": (cutoff - RecordedAt.parse(bars[-1]["end"]).value).total_seconds() if bars else None,
            "market_freshness_evaluated": False,
            "freshness_note": "RESEARCH_READY does not qualify a current opportunity; consumer must apply its frozen horizon/freshness policy",
            "corrections": corrections,
            "publication_batches_limit": 20,
        },
        "research_bar_purpose": "RESEARCH",
        "research_bar_quality": "Q2_RESEARCH",
        "research_bar_execution_authority": False,
    }


def fetch_research_bars(
    *,
    grant: Mapping[str, Any],
    credentials_file: Path,
    data_length: int = 201,
    duration_seconds: int = 60,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    api_factory: Callable[[str, str], Any] | None = None,
    inspection_daily: bool = False,
    instrument: str | None = None,
) -> tuple[list[dict[str, object]], datetime]:
    """Source-only fetch. CLI watchdog bounds SDK login/initial serial blocking too."""
    validate_grant(grant, clock(), instrument=instrument)  # rights before credentials, import, login or retention
    from .tqsdk_instrument_config import sdk_symbol

    symbol = sdk_symbol(grant["instrument"])
    if type(duration_seconds) is not int:
        raise ValueError("EXPLICIT_INTEGER_BAR_CADENCE_REQUIRED")
    if inspection_daily:
        if duration_seconds != 86400 or type(data_length) is not int or not 3 <= data_length <= 10:
            raise ValueError("BOUNDED_DAILY_RAW_INSPECTION_REQUIRED")
    elif (
        type(data_length) is not int
        or not 3 <= data_length <= 1000
        or type(duration_seconds) is not int
        or not (duration_seconds == 86400 or (60 <= duration_seconds <= 3600 and duration_seconds % 60 == 0))
    ):
        raise ValueError("BOUNDED_BAR_REQUEST_REQUIRED")
    from .tqsdk_quotes import load_tq_credentials

    account, password = load_tq_credentials(credentials_file)
    if api_factory is None:
        import contextlib
        import io

        with contextlib.redirect_stdout(io.StringIO()):
            from importlib import import_module

            sdk = import_module("tqsdk")
            TqApi, TqAuth = sdk.TqApi, sdk.TqAuth

        def sdk_api(account: str, password: str) -> Any:
            return TqApi(auth=TqAuth(account, password))

        api_factory = sdk_api
    api = api_factory(account, password)
    try:
        serial = api.get_kline_serial(symbol, duration_seconds, data_length=data_length)
        rows = [{key: row[key] for key in FIELDS} for row in serial.to_dict("records")]
        acquired = aware(clock())
        validate_grant(grant, acquired)
        return rows, acquired
    finally:
        api.close()


def store_daily_raw_inspection(
    rows: Sequence[Mapping[str, object]],
    *,
    grant: Mapping[str, Any],
    root: Path,
    acquired_at: datetime,
    calendar_source_sha256: str,
    calendar: TradingCalendar,
) -> Path:
    """Private provider-label inspection only, never a normalized or published dataset."""
    import os

    grant_hash = validate_grant(grant, acquired_at)
    from .tqsdk_instrument_config import parse_instrument

    instrument = parse_instrument(grant["instrument"])
    if not any(s.variety.reference_id == instrument.variety.reference_id for s in calendar.schedules):
        raise ValueError("EXACT_INSTRUMENT_CALENDAR_REQUIRED")
    if not 3 <= len(rows) <= 10:
        raise ValueError("BOUNDED_DAILY_RAW_INSPECTION_REQUIRED")
    value = {
        "schema_version": "tqsdk-daily-raw-inspection/1",
        "source_ref": SOURCE,
        "instrument": instrument.reference_id,
        "duration_seconds": 86400,
        "acquired_at": aware(acquired_at).isoformat(),
        "grant_sha256": grant_hash,
        "purpose": "RAW_CAPABILITY_INSPECTION_ONLY",
        "normalized": False,
        "closed_bar_claim": False,
        "quality_assessed": False,
        "decision_eligible": False,
        "execution_authority": False,
        "sql_publication": False,
        "calendar_source_sha256": calendar_source_sha256,
        "calendar_ref": str(calendar.calendar_id),
        "calendar_sha256": calendar.expected_content_sha256,
        "retention_expires_at": min(
            aware(acquired_at) + timedelta(hours=168), RecordedAt.parse(grant["effective_until"]).value
        ).isoformat(),
        "provider_rows": [{k: str(row.get(k)) for k in sorted(FIELDS)} for row in rows],
        "limitations": [
            "Provider daily datetime labels preserved verbatim, not interpreted as a 24-hour wall-clock interval",
            "Newest daily label may refer to next trading date; no row is marked final",
            "Account access and schema only; not a daily hypothesis input or vendor contract",
        ],
    }
    content = _canonical(value).encode()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = root / ("daily-raw-inspection-" + hashlib.sha256(content).hexdigest() + ".json")
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if path.read_bytes() != content:
            raise ValueError("IMMUTABLE_DAILY_INSPECTION_CONFLICT") from None
    else:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
    return path
