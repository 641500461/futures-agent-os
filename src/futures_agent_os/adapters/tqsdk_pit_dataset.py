"""Persist admitted TqSdk quotes as replayable Q2 raw and normalized facts.

This stage never claims Q3/Q4 eligibility. A complete, date-resolved rule and
calendar-backed MarketSnapshot are still required before simulation decisions.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import cast

from futures_agent_os.reference_market_data import (
    ContractRuleVersion,
    DataQualityLevel,
    DatasetLayer,
    DatasetManifest,
    DatasetStore,
    DatasetRecordRef,
    LicenseTerms,
    LocalFileDataStore,
    MarketObservation,
    ObservationKind,
    PointInTimeRecord,
    QualityReport,
    ReferenceProvenance,
    RevisionInfo,
    SourceProvenance,
    SourceTrust,
    StoredDataset,
    TimeCoverage,
    dataset_manifest_sha256,
    sha256_digest,
)
from futures_agent_os.shared_kernel import EntityId, Price, Quantity, RecordedAt, SchemaVersion, canonical_json_text
from futures_agent_os.shared_kernel.observability import JsonValue

from .tqsdk_use_admission import TqAdmittedQuote, TqSourceUseGrant, TqUse


_SCHEMA = SchemaVersion(1, 0)


@dataclass(frozen=True, slots=True)
class TqQuoteDataset:
    raw_manifest: DatasetManifest
    normalized_manifest: DatasetManifest
    observation: MarketObservation


def store_tq_quote_dataset(
    admitted: TqAdmittedQuote,
    *,
    grant: TqSourceUseGrant,
    rule: ContractRuleVersion,
    root: Path,
    ingested_at: RecordedAt,
    stores: tuple[DatasetStore, DatasetStore] | None = None,
) -> TqQuoteDataset:
    """Write exactly one admitted actual-contract quote to immutable local layers."""

    if not isinstance(admitted, TqAdmittedQuote) or not isinstance(grant, TqSourceUseGrant):
        raise TypeError("quote persistence requires admitted quote and source-use grant")
    if not isinstance(rule, ContractRuleVersion) or not isinstance(root, Path):
        raise TypeError("quote persistence requires complete rule and Path")
    if not isinstance(ingested_at, RecordedAt):
        raise TypeError("quote persistence requires typed ingestion time")
    fact = admitted.fact
    if grant.content_sha256 != admitted.grant_content_sha256:
        raise ValueError("quote grant differs from admitted source-use authority")
    if TqUse.LOCAL_RAW_RETENTION not in grant.allowed_uses:
        raise ValueError("raw quote retention is not granted")
    if not grant.recorded_at.value <= ingested_at.value < grant.effective_until.value:
        raise ValueError("source-use grant is not effective at ingestion")
    if admitted.as_of.value > ingested_at.value or fact.acquired_at > admitted.as_of.value:
        raise ValueError("quote admission or acquisition is later than ingestion")
    if admitted.instrument != rule.instrument or admitted.resolution.target != rule.instrument:
        raise ValueError("quote identity differs from complete contract rule")
    if fact.source_ref != grant.source_ref or fact.actual_contract.upper() != admitted.instrument.reference_id:
        raise ValueError("quote source or actual contract differs from admitted identity")
    if f"{admitted.instrument.variety.exchange.value}.{admitted.instrument.variety.code}" not in grant.varieties:
        raise ValueError("quote variety is outside source-use grant")
    if rule.provenance.acquired_at.value > ingested_at.value:
        raise ValueError("contract rule was unavailable at ingestion")
    prices = (fact.last_price, fact.bid_price, fact.ask_price)
    tick = Decimal(str(rule.tick_size.amount))
    lower = Decimal(str(rule.price_limits.lower_limit.amount))
    upper = Decimal(str(rule.price_limits.upper_limit.amount))
    if any(value < lower or value > upper or value % tick != 0 for value in prices):
        raise ValueError("quote price conflicts with exact contract tick or limits")
    if any(size != size.to_integral_value() or size <= 0 for size in (fact.bid_size, fact.ask_size)):
        raise ValueError("quote size must be positive whole lots")
    source_time = RecordedAt.from_datetime(fact.source_time)
    available_time = RecordedAt.from_datetime(fact.acquired_at)
    if source_time.value > available_time.value or available_time.value > ingested_at.value:
        raise ValueError("quote event/availability/ingestion order is invalid")
    coverage = TimeCoverage(source_time, source_time)
    rights = LicenseTerms(
        "TQSDK_SOURCE_USE_GRANT_RECORD",
        ",".join(sorted(item.value for item in grant.allowed_uses)),
        "LOCAL_RAW_RETENTION_GRANT_SCOPED",
        "LOCAL_ONLY" if not grant.redistribution_allowed else "REPORT_EXPORT_SCOPED",
        grant.environment,
    )
    provenance = SourceProvenance("tqsdk", "tqsdk://quote", available_time, source_time, grant.evidence_sha256)
    quality = QualityReport(DataQualityLevel.Q2_RESEARCH, "normalized source quote; Q3/Q4 not assessed", ingested_at)
    revision = RevisionInfo(1, "initial source quote", ingested_at)
    raw_bytes = canonical_json_text(cast(JsonValue, fact.to_dict())).encode("utf-8")
    raw_hash = sha256_digest(raw_bytes)
    raw_manifest = DatasetManifest(
        EntityId.deterministic("dataset", f"raw:{raw_hash}:{grant.content_sha256}"),
        DatasetLayer.RAW,
        f"local://tqsdk/raw/{raw_hash}",
        raw_hash,
        "tqsdk_quote_raw",
        _SCHEMA,
        coverage,
        (admitted.instrument.reference_id,),
        provenance,
        rights,
        ingested_at,
        ingested_at,
        quality,
        revision,
    )
    normalized: dict[str, JsonValue] = {
        "instrument": admitted.instrument.reference_id,
        "event_time": source_time.to_dict(),
        "available_time": available_time.to_dict(),
        "ingested_at": ingested_at.to_dict(),
        "as_of": ingested_at.to_dict(),
        "last_price": str(fact.last_price),
        "bid_price": str(fact.bid_price),
        "ask_price": str(fact.ask_price),
        "bid_size": str(fact.bid_size),
        "ask_size": str(fact.ask_size),
        "quote_unit": rule.tick_size.unit,
        "quote_currency": rule.tick_size.currency,
        "quote_scale": rule.tick_size.scale,
        "rule_id": str(rule.rule_id),
        "grant_content_sha256": grant.content_sha256,
        "raw_manifest_sha256": dataset_manifest_sha256(raw_manifest),
    }
    normalized_bytes = canonical_json_text(normalized).encode("utf-8")
    normalized_hash = sha256_digest(normalized_bytes)
    normalized_manifest = DatasetManifest(
        EntityId.deterministic("dataset", f"normalized:{normalized_hash}"),
        DatasetLayer.NORMALIZED_PIT,
        f"local://tqsdk/normalized/{normalized_hash}",
        normalized_hash,
        "tqsdk_quote_normalized_pit",
        _SCHEMA,
        coverage,
        (admitted.instrument.reference_id,),
        provenance,
        rights,
        ingested_at,
        ingested_at,
        quality,
        revision,
        upstream_manifest_ids=(raw_manifest.dataset_id,),
    )
    normalized_record = PointInTimeRecord(source_time, available_time, normalized)
    normalized_manifest.validate_point_in_time((normalized_record,))
    quote_unit = rule.tick_size.unit
    quote_currency = rule.tick_size.currency
    quote_scale = rule.tick_size.scale

    def price(value: Decimal) -> Price:
        return Price(str(value), quote_currency, quote_unit, quote_scale)

    observation = MarketObservation(
        EntityId.deterministic("market_observation", normalized_hash),
        admitted.instrument,
        ObservationKind.QUOTE,
        source_time,
        available_time,
        ingested_at,
        ReferenceProvenance(fact.source_ref, available_time, source_time, raw_hash),
        SourceTrust.PRIMARY,
        _SCHEMA,
        0,
        DatasetRecordRef(normalized_manifest.dataset_id, "record:0", normalized_hash.removeprefix("sha256:")),
        last_price=price(fact.last_price),
        bid_price=price(fact.bid_price),
        ask_price=price(fact.ask_price),
        bid_size=Quantity(str(fact.bid_size), "lot", 0),
        ask_size=Quantity(str(fact.ask_size), "lot", 0),
    )
    raw_store, normalized_store = stores or (
        LocalFileDataStore(root, DatasetLayer.RAW, packed_quotes=True),
        LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT, packed_quotes=True),
    )
    raw_store.put(StoredDataset(raw_manifest, raw_bytes))
    normalized_store.put(StoredDataset(normalized_manifest, normalized_bytes))
    return TqQuoteDataset(raw_manifest, normalized_manifest, observation)
