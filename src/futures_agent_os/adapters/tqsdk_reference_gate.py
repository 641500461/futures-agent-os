"""Bind a TqSdk actual contract to complete rule and calendar authorities.

This adapter does not create either authority.  It only proves that already
released, immutable registries resolve the same actual Instrument at the same
point in time.  Missing or mismatched references remain fail-closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC

from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    ContractRuleResolver,
    Instrument,
    InstrumentRegistry,
    RuleResolution,
    TradingCalendar,
    TradingDateResolution,
    TradingDateService,
)
from futures_agent_os.shared_kernel import Failure, RecordedAt, ShanghaiTimestamp

from .tqsdk_contract_metadata import TqContractMetadataCandidate


@dataclass(frozen=True, slots=True)
class TqReferenceReleaseCheck:
    """Resolution evidence for one candidate; no order or permission object."""

    actual_contract: str
    as_of: RecordedAt
    instrument_ready: bool
    rule_ready: bool
    calendar_ready: bool
    instrument_registry_id: str | None
    rule_registry_id: str | None
    calendar_id: str | None
    trading_date: str | None
    rule_resolution: RuleResolution | None
    calendar_resolution: TradingDateResolution | None
    blockers: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.actual_contract, str) or not self.actual_contract:
            raise ValueError("reference release check requires an actual contract")
        if not isinstance(self.as_of, RecordedAt):
            raise TypeError("reference release check requires RecordedAt")
        if not all(isinstance(item, bool) for item in (self.instrument_ready, self.rule_ready, self.calendar_ready)):
            raise TypeError("reference release readiness flags must be bool")
        if self.instrument_ready != (self.instrument_registry_id is not None):
            raise ValueError("instrument readiness requires matching registry evidence")
        if self.rule_ready != (self.rule_registry_id is not None and self.rule_resolution is not None):
            raise ValueError("rule readiness requires matching resolution evidence")
        if self.calendar_ready != (self.calendar_id is not None and self.calendar_resolution is not None):
            raise ValueError("calendar readiness requires matching resolution evidence")
        if not isinstance(self.blockers, tuple) or any(not isinstance(item, str) or not item for item in self.blockers):
            raise ValueError("reference release blockers must be canonical strings")

    @property
    def ready(self) -> bool:
        return self.instrument_ready and self.rule_ready and self.calendar_ready and not self.blockers

    def to_dict(self) -> dict[str, object]:
        return {
            "actual_contract": self.actual_contract,
            "as_of": self.as_of.to_dict(),
            "instrument_ready": self.instrument_ready,
            "rule_ready": self.rule_ready,
            "calendar_ready": self.calendar_ready,
            "instrument_registry_id": self.instrument_registry_id,
            "rule_registry_id": self.rule_registry_id,
            "calendar_id": self.calendar_id,
            "trading_date": self.trading_date,
            "rule_id": str(self.rule_resolution.rule.rule_id) if self.rule_resolution is not None else None,
            "rule_version": self.rule_resolution.rule.version if self.rule_resolution is not None else None,
            "rule_content_sha256": (
                self.rule_resolution.rule_content_sha256 if self.rule_resolution is not None else None
            ),
            "calendar_revision_id": (
                str(self.calendar_resolution.schedule.revision_id) if self.calendar_resolution is not None else None
            ),
            "blockers": list(self.blockers),
            "ready": self.ready,
        }


def check_tq_reference_release(
    candidate: TqContractMetadataCandidate,
    *,
    instrument_registry: InstrumentRegistry,
    rule_registry: ContractRuleRegistry,
    trading_calendar: TradingCalendar,
    market_time: ShanghaiTimestamp,
    as_of: RecordedAt,
) -> TqReferenceReleaseCheck:
    """Require one exact Instrument, complete rule, and calendar resolution."""

    if not isinstance(candidate, TqContractMetadataCandidate):
        raise TypeError("reference gate requires a metadata candidate")
    if not isinstance(instrument_registry, InstrumentRegistry):
        raise TypeError("reference gate requires an InstrumentRegistry")
    if not isinstance(rule_registry, ContractRuleRegistry):
        raise TypeError("reference gate requires a ContractRuleRegistry")
    if not isinstance(trading_calendar, TradingCalendar):
        raise TypeError("reference gate requires a TradingCalendar")
    if not isinstance(market_time, ShanghaiTimestamp) or not isinstance(as_of, RecordedAt):
        raise TypeError("reference gate requires ShanghaiTimestamp and RecordedAt")
    blockers: list[str] = []
    if market_time.value.astimezone(UTC) > as_of.value:
        blockers.append("market_time_after_as_of")

    instrument_outcome = instrument_registry.resolve(candidate.actual_contract, as_of)
    target: Instrument | None = None
    instrument_registry_id: str | None = None
    if isinstance(instrument_outcome, Failure):
        blockers.append(f"instrument:{instrument_outcome.reason_code.value}")
    elif not isinstance(instrument_outcome.target, Instrument):
        blockers.append("instrument:not_exact_instrument")
    else:
        target = instrument_outcome.target
        instrument_registry_id = str(instrument_outcome.registry_id)

    calendar_resolution: TradingDateResolution | None = None
    calendar_id: str | None = str(trading_calendar.calendar_id)
    if target is not None:
        calendar_outcome = TradingDateService(trading_calendar).resolve(target.variety, market_time, as_of)
        if isinstance(calendar_outcome, Failure):
            blockers.append(f"calendar:{calendar_outcome.reason_code.value}")
        else:
            calendar_resolution = calendar_outcome

    rule_resolution: RuleResolution | None = None
    rule_registry_id: str | None = str(rule_registry.registry_id)
    if target is not None and calendar_resolution is not None:
        rule_outcome = ContractRuleResolver(rule_registry).resolve(target, calendar_resolution.trading_date, as_of)
        if isinstance(rule_outcome, Failure):
            blockers.append(f"rule:{rule_outcome.reason_code.value}")
        else:
            rule_resolution = rule_outcome
            if rule_resolution.rule.instrument != target:
                blockers.append("rule:instrument_mismatch")

    return TqReferenceReleaseCheck(
        candidate.actual_contract,
        as_of,
        target is not None and not any(item.startswith("instrument:") for item in blockers),
        rule_resolution is not None and not any(item.startswith("rule:") for item in blockers),
        calendar_resolution is not None and not any(item.startswith("calendar:") for item in blockers),
        instrument_registry_id,
        rule_registry_id if rule_resolution is not None else None,
        calendar_id if calendar_resolution is not None else None,
        str(calendar_resolution.trading_date) if calendar_resolution is not None else None,
        rule_resolution,
        calendar_resolution,
        tuple(dict.fromkeys(blockers)),
    )


__all__ = ["TqReferenceReleaseCheck", "check_tq_reference_release"]
