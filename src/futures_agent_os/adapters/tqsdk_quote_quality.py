"""Promote an immutable TqSdk quote window only after deterministic Q4 checks.

Q4 here means suitable as a quote input to local simulation.  It does not
grant source rights, resolve a trading date, certify contract rules, or create
an order.  Those independent owners remain mandatory at MarketSnapshot time.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
from typing import cast

from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    DynamicPriceLimitContext,
    DataQualityLevel,
    DatasetLayer,
    DatasetManifest,
    DatasetStore,
    DatasetRecordRef,
    LocalFileDataStore,
    MarketObservation,
    MarketQualityPolicy,
    MarketSnapshot,
    PointInTimeRecord,
    QualityReport,
    RevisionInfo,
    SourceProvenance,
    SnapshotPurpose,
    StoredDataset,
    TimeCoverage,
    TradingCalendar,
    TradingDateResolution,
    Resolution,
    RuleResolution,
    sha256_digest,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_json_text, canonical_sha256
from futures_agent_os.shared_kernel.observability import JsonValue

from .tqsdk_pit_dataset import TqQuoteDataset


@dataclass(frozen=True, slots=True)
class TqQuoteWindowQualityPolicy:
    policy_id: str
    minimum_samples: int
    maximum_source_gap: timedelta
    maximum_source_to_available: timedelta
    maximum_available_to_ingested: timedelta
    maximum_latest_age: timedelta

    def __post_init__(self) -> None:
        if not self.policy_id.strip() or self.policy_id != self.policy_id.strip():
            raise ValueError("quote quality policy requires a stable id")
        if isinstance(self.minimum_samples, bool) or self.minimum_samples < 3:
            raise ValueError("Q4 quote quality requires at least three samples")
        limits = (
            self.maximum_source_gap,
            self.maximum_source_to_available,
            self.maximum_available_to_ingested,
            self.maximum_latest_age,
        )
        if any(not isinstance(value, timedelta) or value <= timedelta(0) for value in limits):
            raise ValueError("quote quality time limits must be positive")


LOCAL_SIMULATION_Q4_POLICY_V1 = TqQuoteWindowQualityPolicy(
    "tqsdk-local-simulation-q4-v1",
    3,
    timedelta(seconds=5),
    timedelta(seconds=5),
    timedelta(seconds=5),
    timedelta(seconds=5),
)


@dataclass(frozen=True, slots=True)
class TqCertifiedQuoteWindow:
    manifest: DatasetManifest
    latest_observation: MarketObservation
    sample_count: int
    maximum_source_gap_seconds: float
    maximum_source_to_available_seconds: float
    maximum_available_to_ingested_seconds: float
    latest_age_seconds: float
    policy_id: str


def assemble_tq_market_snapshot(
    certified: TqCertifiedQuoteWindow,
    *,
    trading_date_resolution: TradingDateResolution,
    trading_calendar: TradingCalendar,
    reference_resolution: Resolution,
    contract_rule_registry: ContractRuleRegistry,
    rule_resolution: RuleResolution,
    quality_policy: MarketQualityPolicy,
    purpose: SnapshotPurpose = SnapshotPurpose.EXECUTION,
    dynamic_price_limit_context: DynamicPriceLimitContext | None = None,
) -> MarketSnapshot:
    """Bind a certified quote window to all deterministic PIT authorities."""

    if not isinstance(certified, TqCertifiedQuoteWindow):
        raise TypeError("snapshot assembly requires a certified quote window")
    if certified.manifest.quality.level is not DataQualityLevel.Q4_EXECUTION:
        raise ValueError("snapshot assembly requires Q4 execution-quality data")
    observation = certified.latest_observation
    if (
        observation.dataset_record_ref is None
        or observation.dataset_record_ref.manifest_id != certified.manifest.dataset_id
    ):
        raise ValueError("certified observation is not bound to its Q4 manifest")
    if observation.reference != reference_resolution.target or observation.reference != rule_resolution.rule.instrument:
        raise ValueError("snapshot authorities do not bind the certified actual contract")
    if rule_resolution.as_of != certified.manifest.as_of or trading_date_resolution.as_of != certified.manifest.as_of:
        raise ValueError("snapshot authorities are not point-in-time aligned with the Q4 manifest")
    if not isinstance(purpose, SnapshotPurpose):
        raise TypeError("snapshot purpose must be a SnapshotPurpose")
    return MarketSnapshot.freeze(
        EntityId.deterministic("market_snapshot", f"tqsdk-q4:{certified.manifest.dataset_id}:{purpose.value}"),
        certified.manifest.as_of,
        trading_date_resolution,
        trading_calendar,
        (observation,),
        (reference_resolution,),
        contract_rule_registry,
        rule_resolution,
        certified.manifest,
        certified.manifest.schema_version,
        quality_policy,
        purpose,
        dynamic_price_limit_context,
    )


def certify_tq_quote_window(
    datasets: tuple[TqQuoteDataset, ...],
    *,
    root: Path,
    as_of: RecordedAt,
    policy: TqQuoteWindowQualityPolicy = LOCAL_SIMULATION_Q4_POLICY_V1,
    stores: tuple[DatasetStore, DatasetStore] | None = None,
    source_context: tuple[TqQuoteDataset, ...] = (),
) -> TqCertifiedQuoteWindow:
    """Create a Q4 immutable window after all source and storage checks pass."""

    if not isinstance(datasets, tuple) or any(not isinstance(item, TqQuoteDataset) for item in datasets):
        raise TypeError("quote quality certification requires a typed dataset tuple")
    if not isinstance(root, Path) or not isinstance(as_of, RecordedAt):
        raise TypeError("quote quality certification requires Path and RecordedAt")
    if not isinstance(policy, TqQuoteWindowQualityPolicy):
        raise TypeError("quote quality certification requires a typed policy")
    if len(datasets) < policy.minimum_samples:
        raise ValueError("quote window has too few samples for Q4")

    ordered = tuple(sorted(datasets, key=lambda item: item.observation.event_time.value))
    raw_store, normalized_store = stores or (
        LocalFileDataStore(root, DatasetLayer.RAW, packed_quotes=True),
        LocalFileDataStore(root, DatasetLayer.NORMALIZED_PIT, packed_quotes=True),
    )
    payloads: list[dict[str, JsonValue]] = []
    observations = tuple(item.observation for item in ordered)
    first = ordered[0]
    instrument = first.observation.reference
    license_terms = first.normalized_manifest.license
    source_identity = (
        first.normalized_manifest.provenance.source_name,
        first.normalized_manifest.provenance.source_uri,
        first.normalized_manifest.provenance.source_revision,
    )
    rule_id: str | None = None
    grant_sha256: str | None = None

    for item in ordered:
        raw = raw_store.get(item.raw_manifest.dataset_id)
        normalized = normalized_store.get(item.normalized_manifest.dataset_id)
        if raw.manifest != item.raw_manifest or normalized.manifest != item.normalized_manifest:
            raise ValueError("quote window storage differs from supplied immutable manifests")
        if item.normalized_manifest.quality.level is not DataQualityLevel.Q2_RESEARCH:
            raise ValueError("quote window inputs must be source-normalized Q2 datasets")
        if item.normalized_manifest.upstream_manifest_ids != (item.raw_manifest.dataset_id,):
            raise ValueError("quote window input has invalid raw lineage")
        if item.observation.reference != instrument or item.normalized_manifest.license != license_terms:
            raise ValueError("quote window crosses instrument or source-use authority")
        provenance = item.normalized_manifest.provenance
        if (provenance.source_name, provenance.source_uri, provenance.source_revision) != source_identity:
            raise ValueError("quote window crosses source provenance")
        record_ref = item.observation.dataset_record_ref
        if record_ref is None or record_ref.manifest_id != item.normalized_manifest.dataset_id:
            raise ValueError("quote window observation is not bound to its normalized manifest")
        try:
            decoded = json.loads(normalized.content)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("quote window normalized content is invalid JSON") from error
        if not isinstance(decoded, dict) or any(not isinstance(key, str) for key in decoded):
            raise ValueError("quote window normalized content must be an object")
        payload = cast(dict[str, JsonValue], decoded)
        if payload.get("instrument") != item.observation.reference_id:
            raise ValueError("quote window normalized identity differs from observation")
        current_rule_id = payload.get("rule_id")
        current_grant_sha256 = payload.get("grant_content_sha256")
        if not isinstance(current_rule_id, str) or not isinstance(current_grant_sha256, str):
            raise ValueError("quote window normalized rule or grant identity is missing")
        rule_id = rule_id or current_rule_id
        grant_sha256 = grant_sha256 or current_grant_sha256
        if current_rule_id != rule_id or current_grant_sha256 != grant_sha256:
            raise ValueError("quote window crosses contract rule or grant version")
        payloads.append(payload)

    required_uses = {"SIMULATION_DECISION", "SIMULATION_EXECUTION", "LOCAL_RAW_RETENTION"}
    allowed_uses = {part.strip().upper() for part in license_terms.allowed_use.split(",")}
    if not required_uses.issubset(allowed_uses):
        raise ValueError("quote window license does not permit retained simulation execution")

    _require_strictly_increasing(tuple(item.event_time for item in observations), "source")
    _require_monotonic(tuple(item.available_time for item in observations), "availability")
    _require_monotonic(tuple(item.ingested_at for item in observations), "ingestion")
    if any(item.ingested_at.value > as_of.value for item in observations):
        raise ValueError("quote window includes a sample unavailable at as_of")
    if any(
        item.bid_price is None
        or item.ask_price is None
        or item.last_price is None
        or item.bid_size is None
        or item.ask_size is None
        or Decimal(str(item.bid_price.amount)) > Decimal(str(item.ask_price.amount))
        or Decimal(str(item.bid_size.amount)) <= 0
        or Decimal(str(item.ask_size.amount)) <= 0
        for item in observations
    ):
        raise ValueError("quote window contains an invalid two-sided quote")

    source_gaps = tuple(
        later.event_time.value - earlier.event_time.value for earlier, later in zip(observations, observations[1:])
    )
    source_to_available = tuple(item.available_time.value - item.event_time.value for item in observations)
    available_to_ingested = tuple(item.ingested_at.value - item.available_time.value for item in observations)
    latest_age = as_of.value - observations[-1].event_time.value
    maximum_source_gap = max(source_gaps)
    maximum_source_to_available = max(source_to_available)
    maximum_available_to_ingested = max(available_to_ingested)
    if maximum_source_gap > policy.maximum_source_gap:
        raise ValueError("quote window source gap exceeds Q4 policy")
    if maximum_source_to_available > policy.maximum_source_to_available:
        raise ValueError("quote window source availability latency exceeds Q4 policy")
    if maximum_available_to_ingested > policy.maximum_available_to_ingested:
        raise ValueError("quote window ingestion latency exceeds Q4 policy")
    if latest_age < timedelta(0) or latest_age > policy.maximum_latest_age:
        raise ValueError("quote window latest sample is outside Q4 freshness policy")

    window: dict[str, JsonValue] = {
        "policy_id": policy.policy_id,
        "instrument": observations[-1].reference_id,
        "rule_id": rule_id,
        "grant_content_sha256": grant_sha256,
        "as_of": as_of.to_dict(),
        "samples": tuple(cast(JsonValue, payload) for payload in payloads),
    }
    if source_context:
        window["source_context_manifest_ids"] = tuple(
            str(item.normalized_manifest.dataset_id) for item in source_context
        )
        window["source_context_role"] = "retained daily metadata; not execution samples or observation continuity"
    content = canonical_json_text(window).encode("utf-8")
    content_hash = sha256_digest(content)
    for context in source_context:
        if context.observation.reference != instrument or context.normalized_manifest.license != license_terms:
            raise ValueError("Q4 context differs from exact instrument or source-use authority")
        if (
            raw_store.get(context.raw_manifest.dataset_id).manifest != context.raw_manifest
            or normalized_store.get(context.normalized_manifest.dataset_id).manifest != context.normalized_manifest
        ):
            raise ValueError("Q4 context lineage is absent from immutable source stores")
        if context.observation.ingested_at.value > as_of.value:
            raise ValueError("Q4 context was not available at as_of")
    upstream_ids = tuple(dict.fromkeys(item.normalized_manifest.dataset_id for item in (*ordered, *source_context)))
    context_identity = ":".join(str(item) for item in upstream_ids) if source_context else ""
    manifest = DatasetManifest(
        EntityId.deterministic("dataset", f"q4-window:{content_hash}:{policy.policy_id}" + context_identity),
        DatasetLayer.NORMALIZED_PIT,
        f"local://tqsdk/q4-window/{content_hash}",
        content_hash,
        "tqsdk_quote_q4_window",
        first.normalized_manifest.schema_version,
        TimeCoverage(
            min((item.observation.event_time for item in (*ordered, *source_context)), key=lambda at: at.value),
            observations[-1].event_time,
        ),
        (observations[-1].reference_id,),
        SourceProvenance("tqsdk", "tqsdk://quote/q4-window", as_of, observations[-1].event_time, policy.policy_id),
        license_terms,
        as_of,
        as_of,
        QualityReport(
            DataQualityLevel.Q4_EXECUTION,
            "deterministic local-simulation quote-window checks passed",
            as_of,
        ),
        RevisionInfo(1, "initial Q4 local-simulation quote window", as_of),
        generated_by=policy.policy_id,
        upstream_manifest_ids=upstream_ids,
    )
    records = tuple(
        PointInTimeRecord(observation.event_time, observation.available_time, cast(dict[str, object], payload))
        for observation, payload in zip(observations, payloads)
    )
    manifest.validate_point_in_time(records)
    latest_payload = cast(JsonValue, payloads[-1])
    latest_observation = replace(
        observations[-1],
        dataset_record_ref=DatasetRecordRef(
            manifest.dataset_id,
            f"samples/{len(observations) - 1}",
            canonical_sha256(latest_payload),
        ),
    )
    normalized_store.put(StoredDataset(manifest, content))
    return TqCertifiedQuoteWindow(
        manifest,
        latest_observation,
        len(observations),
        maximum_source_gap.total_seconds(),
        maximum_source_to_available.total_seconds(),
        maximum_available_to_ingested.total_seconds(),
        latest_age.total_seconds(),
        policy.policy_id,
    )


def _require_strictly_increasing(values: tuple[RecordedAt, ...], label: str) -> None:
    if any(later.value <= earlier.value for earlier, later in zip(values, values[1:])):
        raise ValueError(f"quote window {label} times must be strictly increasing")


def _require_monotonic(values: tuple[RecordedAt, ...], label: str) -> None:
    if any(later.value < earlier.value for earlier, later in zip(values, values[1:])):
        raise ValueError(f"quote window {label} times must be monotonic")
