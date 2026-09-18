"""Exact source-use admission for TqSdk facts before downstream snapshots.

An account login is not a data-use grant. This boundary requires a separately
recorded, PIT-visible grant and still does not certify Q3/Q4 data or trading.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from futures_agent_os.reference_market_data import Instrument, InstrumentRegistry, Resolution, SnapshotPurpose
from futures_agent_os.shared_kernel import Failure, ReasonCode, RecordedAt, canonical_sha256

from .tqsdk_quotes import TqQuoteFact, _identity, read_tq_quotes


class TqUse(StrEnum):
    DISPLAY = "DISPLAY"
    RESEARCH = "RESEARCH"
    BACKTEST = "BACKTEST"
    SIMULATION_DECISION = "SIMULATION_DECISION"
    SIMULATION_EXECUTION = "SIMULATION_EXECUTION"
    LOCAL_RAW_RETENTION = "LOCAL_RAW_RETENTION"
    REPORT_EXPORT = "REPORT_EXPORT"


_REQUIRED_BY_PURPOSE = {
    SnapshotPurpose.DISPLAY: frozenset((TqUse.DISPLAY,)),
    SnapshotPurpose.RESEARCH: frozenset((TqUse.RESEARCH,)),
    SnapshotPurpose.BACKTEST: frozenset((TqUse.BACKTEST,)),
    SnapshotPurpose.EXECUTION: frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)),
}


@dataclass(frozen=True, slots=True)
class TqSourceUseGrant:
    """A versioned operator record of reviewed source terms, not source terms itself."""

    source_ref: str
    varieties: frozenset[str]
    allowed_uses: frozenset[TqUse]
    evidence_ref: str
    evidence_sha256: str
    recorded_at: RecordedAt
    effective_until: RecordedAt
    redistribution_allowed: bool
    environment: str

    def __post_init__(self) -> None:
        if self.source_ref != "tqsdk:quote:v1":
            raise ValueError("TqSdk grant must identify the exact quote source")
        if (
            not isinstance(self.varieties, frozenset)
            or not self.varieties
            or any(not isinstance(item, str) or item != item.upper() or "." not in item for item in self.varieties)
        ):
            raise ValueError("TqSdk grant requires explicit canonical exchange varieties")
        for variety in self.varieties:
            exchange, code = variety.split(".", 1)
            try:
                parsed_exchange, parsed_code, is_main = _identity(f"KQ.m@{exchange}.{code}")
            except ValueError as error:
                raise ValueError("TqSdk grant has an invalid variety") from error
            if is_main is False or f"{parsed_exchange.value}.{parsed_code}" != variety:
                raise ValueError("TqSdk grant has an invalid variety")
        if (
            not isinstance(self.allowed_uses, frozenset)
            or not self.allowed_uses
            or any(not isinstance(item, TqUse) for item in self.allowed_uses)
        ):
            raise ValueError("TqSdk grant requires typed permitted uses")
        if not self.evidence_ref.strip() or self.evidence_ref != self.evidence_ref.strip():
            raise ValueError("TqSdk grant requires an exact source-rights evidence reference")
        if len(self.evidence_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in self.evidence_sha256):
            raise ValueError("TqSdk grant requires an evidence SHA-256")
        if not isinstance(self.recorded_at, RecordedAt) or not isinstance(self.effective_until, RecordedAt):
            raise TypeError("TqSdk grant requires typed PIT times")
        if self.effective_until.value <= self.recorded_at.value:
            raise ValueError("TqSdk grant must expire after its recorded time")
        if not isinstance(self.redistribution_allowed, bool) or self.environment != "LOCAL_ONLY":
            raise ValueError("TqSdk grant must declare local environment and redistribution policy")

    @property
    def content_sha256(self) -> str:
        return canonical_sha256(
            {
                "source_ref": self.source_ref,
                "varieties": tuple(sorted(self.varieties)),
                "allowed_uses": tuple(sorted(item.value for item in self.allowed_uses)),
                "evidence_ref": self.evidence_ref,
                "evidence_sha256": self.evidence_sha256,
                "recorded_at": self.recorded_at.to_dict(),
                "effective_until": self.effective_until.to_dict(),
                "redistribution_allowed": self.redistribution_allowed,
                "environment": self.environment,
            }
        )


@dataclass(frozen=True, slots=True)
class TqAdmittedQuote:
    """An authorized fact, not a MarketSnapshot or a trading permission."""

    fact: TqQuoteFact
    instrument: Instrument
    resolution: Resolution
    purpose: SnapshotPurpose
    as_of: RecordedAt
    grant_content_sha256: str


def admit_tq_quote(
    fact: TqQuoteFact,
    *,
    registry: InstrumentRegistry,
    grant: TqSourceUseGrant | None,
    purpose: SnapshotPurpose,
    as_of: RecordedAt,
    retain_raw: bool = False,
    report_export: bool = False,
) -> TqAdmittedQuote | Failure:
    """Bind a normalized quote to exact identity and source-use authority."""

    if not isinstance(fact, TqQuoteFact) or not isinstance(registry, InstrumentRegistry):
        raise TypeError("TqSdk admission requires a source fact and InstrumentRegistry")
    if not isinstance(purpose, SnapshotPurpose) or not isinstance(as_of, RecordedAt):
        raise TypeError("TqSdk admission requires typed purpose and as_of")
    if not isinstance(retain_raw, bool) or not isinstance(report_export, bool):
        raise TypeError("TqSdk admission use flags must be bool")
    if grant is None:
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "TqSdk source-use grant is missing")
    if not isinstance(grant, TqSourceUseGrant):
        raise TypeError("TqSdk admission grant must be typed")
    if grant.recorded_at.value > as_of.value or as_of.value >= grant.effective_until.value:
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "TqSdk source-use grant is not PIT effective")
    if fact.source_ref != grant.source_ref:
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "quote source differs from grant")
    if not isinstance(fact.acquired_at, datetime) or not isinstance(fact.source_time, datetime):
        return Failure(ReasonCode.DATA_TIMESTAMP_UNTRUSTED, "quote times are invalid")
    if fact.acquired_at.tzinfo is None or fact.source_time.tzinfo is None:
        return Failure(ReasonCode.DATA_TIMESTAMP_UNTRUSTED, "quote times lack timezone")
    if fact.source_time > fact.acquired_at or fact.acquired_at > as_of.value:
        return Failure(ReasonCode.DATA_FUTURE, "quote was not available at as_of")
    try:
        exchange, variety, is_main = _identity(fact.actual_contract)
    except ValueError:
        return Failure(ReasonCode.INVALID_IDENTIFIER, "quote actual contract is invalid")
    if is_main or fact.variety != variety or f"{exchange.value}.{variety}" not in grant.varieties:
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "quote contract is outside granted variety scope")
    required = _REQUIRED_BY_PURPOSE[purpose]
    if not required.issubset(grant.allowed_uses):
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "quote use is outside reviewed source terms")
    if retain_raw and TqUse.LOCAL_RAW_RETENTION not in grant.allowed_uses:
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "raw quote retention is not granted")
    if report_export and (TqUse.REPORT_EXPORT not in grant.allowed_uses or not grant.redistribution_allowed):
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "quote report export is not granted")
    resolution = registry.resolve(fact.actual_contract, as_of)
    if isinstance(resolution, Failure):
        return resolution
    if not isinstance(resolution.target, Instrument):
        return Failure(ReasonCode.INSTRUMENT_NOT_TRADEABLE, "quote must bind an actual Instrument")
    if resolution.target.reference_id != fact.actual_contract.upper():
        return Failure(ReasonCode.DATA_CONFLICT, "quote contract differs from registry Instrument")
    return TqAdmittedQuote(fact, resolution.target, resolution, purpose, as_of, grant.content_sha256)


def read_tq_quotes_for_purpose(
    symbols: tuple[str, ...],
    *,
    registry: InstrumentRegistry,
    grants: tuple[TqSourceUseGrant, ...],
    purpose: SnapshotPurpose,
    as_of: RecordedAt | None = None,
    account: str | None = None,
    password: str | None = None,
    timeout_seconds: int = 10,
    max_age_seconds: int = 120,
    retain_raw: bool = False,
    report_export: bool = False,
) -> tuple[TqAdmittedQuote, ...] | Failure:
    """Read once, admit all exact contracts or return no usable batch."""

    if not isinstance(grants, tuple) or any(not isinstance(item, TqSourceUseGrant) for item in grants):
        raise TypeError("TqSdk source-use grants must be a typed tuple")
    if not grants:
        return Failure(ReasonCode.DATA_PURPOSE_DENIED, "TqSdk source-use grant is missing")
    facts = read_tq_quotes(
        symbols,
        timeout_seconds=timeout_seconds,
        max_age_seconds=max_age_seconds,
        account=account,
        password=password,
    )
    resolved_as_of = as_of or RecordedAt.from_datetime(datetime.now(UTC))
    admitted: list[TqAdmittedQuote] = []
    for fact in facts:
        exchange, variety, _ = _identity(fact.actual_contract)
        scoped = tuple(
            grant
            for grant in grants
            if grant.source_ref == fact.source_ref and f"{exchange.value}.{variety}" in grant.varieties
        )
        if len(scoped) > 1:
            return Failure(ReasonCode.DATA_CONFLICT, "multiple source-use grants cover the same quote")
        outcome = admit_tq_quote(
            fact,
            registry=registry,
            grant=scoped[0] if scoped else None,
            purpose=purpose,
            as_of=resolved_as_of,
            retain_raw=retain_raw,
            report_export=report_export,
        )
        if isinstance(outcome, Failure):
            return outcome
        admitted.append(outcome)
    return tuple(admitted)
