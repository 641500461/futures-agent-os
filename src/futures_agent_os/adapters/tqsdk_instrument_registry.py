"""Build a bounded PIT instrument-identity release from validated source facts.

This publishes identity only. It cannot grant data-use, complete rules,
calendar, market-snapshot quality, or simulation execution eligibility.
"""

from __future__ import annotations

from datetime import timedelta

from futures_agent_os.reference_market_data.instrument_registry import (
    AliasMapping,
    DominantContractReference,
    EffectiveInterval,
    Instrument,
    InstrumentRegistry,
    ReferenceProvenance,
    Variety,
    registry_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from .tqsdk_contract_metadata import TqContractMetadataCandidate
from .tqsdk_quotes import TqQuoteError, _identity


def build_tq_instrument_registry(
    candidates: tuple[TqContractMetadataCandidate, ...],
    *,
    main_binding_ttl: timedelta = timedelta(seconds=60),
    release_version: int = 1,
) -> InstrumentRegistry:
    """Freeze exact contract and short-lived dominant mappings, never a rule set."""

    if not candidates or len({item.requested_symbol for item in candidates}) != len(candidates):
        raise TqQuoteError("instrument release requires unique source symbols")
    if main_binding_ttl <= timedelta(0) or main_binding_ttl > timedelta(minutes=5):
        raise TqQuoteError("dominant binding validity must be short and explicit")
    if isinstance(release_version, bool) or not isinstance(release_version, int) or release_version < 1:
        raise TqQuoteError("instrument release version must be positive")
    aliases: list[AliasMapping] = []
    seen_contracts: set[str] = set()
    seen_varieties: set[str] = set()
    for candidate in candidates:
        if not isinstance(candidate, TqContractMetadataCandidate):
            raise TypeError("instrument release requires validated Tq contract candidates")
        exchange, variety_code, is_main = _identity(candidate.requested_symbol)
        actual_exchange, actual_variety, actual_is_main = _identity(candidate.actual_contract)
        if actual_is_main or actual_exchange is not exchange or actual_variety != variety_code:
            raise TqQuoteError("candidate actual contract differs from source variety")
        if candidate.actual_contract.upper() in seen_contracts:
            raise TqQuoteError("instrument release cannot repeat an actual contract")
        seen_contracts.add(candidate.actual_contract.upper())
        if candidate.source_time > candidate.acquired_at or candidate.expire_at <= candidate.acquired_at:
            raise TqQuoteError("candidate has impossible source or expiry time")
        acquired = RecordedAt.from_datetime(candidate.acquired_at)
        expiry = RecordedAt.from_datetime(candidate.expire_at)
        variety = Variety(exchange, variety_code, f"{exchange.value}.{variety_code}")
        instrument = Instrument(variety, candidate.actual_contract.split(".", 1)[1][len(variety_code) :])
        if instrument.reference_id != candidate.actual_contract.upper():
            raise TqQuoteError("candidate actual contract cannot map to canonical Instrument")
        candidate_hash = candidate.to_dict()["content_sha256"]
        assert isinstance(candidate_hash, str)
        provenance = ReferenceProvenance(
            source_ref=f"tqsdk:contract-metadata:v1:{candidate.requested_symbol}",
            acquired_at=acquired,
            source_revision=candidate_hash,
        )
        contract_interval = EffectiveInterval(acquired, expiry)
        if variety.reference_id not in seen_varieties:
            aliases.append(AliasMapping(variety.reference_id, variety, contract_interval, 1, provenance))
            seen_varieties.add(variety.reference_id)
        aliases.append(AliasMapping(instrument.reference_id, instrument, contract_interval, 1, provenance))
        if is_main:
            binding_until = min(candidate.expire_at, candidate.acquired_at + main_binding_ttl)
            binding_interval = EffectiveInterval(acquired, RecordedAt.from_datetime(binding_until))
            dominant = DominantContractReference(variety, instrument, binding_interval, 1, provenance)
            aliases.append(AliasMapping(dominant.reference_id, dominant, binding_interval, 1, provenance))
    frozen_aliases = tuple(aliases)
    digest = registry_content_sha256(frozen_aliases)
    return InstrumentRegistry(
        registry_id=EntityId.deterministic("instrument_registry", digest),
        release_version=release_version,
        aliases=frozen_aliases,
        expected_content_sha256=digest,
    )
