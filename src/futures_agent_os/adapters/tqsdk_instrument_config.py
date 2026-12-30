"""Configured research identities; no listing, data-use, rule or execution authority."""

from __future__ import annotations


from futures_agent_os.reference_market_data import (
    AliasMapping,
    EffectiveInterval,
    Exchange,
    Instrument,
    InstrumentRegistry,
    ReferenceProvenance,
    registry_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt


def parse_instrument(value: str) -> Instrument:
    return Instrument.from_reference_id(value)


def sdk_symbol(instrument: str) -> str:
    target = parse_instrument(instrument)
    product = target.variety.code
    if target.exchange in {Exchange.SHFE, Exchange.DCE, Exchange.INE}:
        product = product.lower()
    return f"{target.exchange.value}.{product}{target.delivery_code}"


def research_registry(target: Instrument, as_of: RecordedAt) -> InstrumentRegistry:
    """Map the caller's explicit identity for calendar loading only.

    Calendar schedule provenance and its actual availability are still validated
    separately. This registry establishes no execution registration or data right.
    """
    provenance = ReferenceProvenance("configured:research-identity:" + target.reference_id, as_of)
    aliases = (
        AliasMapping(target.variety.reference_id, target.variety, EffectiveInterval(as_of), 1, provenance),
        AliasMapping(target.reference_id, target, EffectiveInterval(as_of), 1, provenance),
    )
    digest = registry_content_sha256(aliases)
    return InstrumentRegistry(EntityId.deterministic("instrument_registry", digest), 1, aliases, digest)
