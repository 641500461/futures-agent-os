"""Live-source data use is explicit and separate from TqSdk login and identity."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteFact
from futures_agent_os.adapters.tqsdk_use_admission import (
    TqAdmittedQuote,
    TqSourceUseGrant,
    TqUse,
    admit_tq_quote,
    read_tq_quotes_for_purpose,
)
from futures_agent_os.reference_market_data import SnapshotPurpose
from futures_agent_os.shared_kernel import Failure, ReasonCode, RecordedAt


_AT = datetime(2026, 9, 18, 7, 0, tzinfo=UTC)


def _candidate() -> TqContractMetadataCandidate:
    return TqContractMetadataCandidate(
        "KQ.m@DCE.i",
        "DCE.i2701",
        _AT - timedelta(milliseconds=100),
        _AT,
        Decimal("0.5"),
        1,
        100,
        Decimal("650"),
        Decimal("750"),
        1,
        _AT + timedelta(days=120),
        (("day", "09:00:00", "15:00:00"),),
    )


def _fact() -> TqQuoteFact:
    return TqQuoteFact(
        "KQ.m@DCE.i",
        "DCE.i2701",
        "I",
        _AT,
        _AT + timedelta(seconds=1),
        Decimal("710.5"),
        Decimal("710"),
        Decimal("711"),
        Decimal("20"),
        Decimal("30"),
    )


def _grant(*uses: TqUse) -> TqSourceUseGrant:
    return TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset(("DCE.I",)),
        frozenset(uses),
        "evidence://test/provider-terms/version-1",
        "a" * 64,
        RecordedAt.from_datetime(_AT),
        RecordedAt.from_datetime(_AT + timedelta(days=1)),
        False,
        "LOCAL_ONLY",
    )


def _admit(
    grant: TqSourceUseGrant | None,
    *,
    purpose: SnapshotPurpose = SnapshotPurpose.EXECUTION,
    fact: TqQuoteFact | None = None,
    as_of: datetime = _AT + timedelta(seconds=2),
    retain_raw: bool = False,
    report_export: bool = False,
) -> TqAdmittedQuote | Failure:
    return admit_tq_quote(
        fact or _fact(),
        registry=build_tq_instrument_registry((_candidate(),)),
        grant=grant,
        purpose=purpose,
        as_of=RecordedAt.from_datetime(as_of),
        retain_raw=retain_raw,
        report_export=report_export,
    )


def test_account_login_and_reference_identity_never_imply_use_grant() -> None:
    assert _admit(None) == Failure(ReasonCode.DATA_PURPOSE_DENIED, "TqSdk source-use grant is missing")
    assert _admit(_grant(TqUse.RESEARCH)) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "quote use is outside reviewed source terms"
    )
    assert _admit(_grant(TqUse.SIMULATION_DECISION)) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "quote use is outside reviewed source terms"
    )


def test_exact_use_and_actual_contract_can_be_admitted_without_trading_authority() -> None:
    granted = _grant(TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)
    admitted = _admit(granted)
    assert isinstance(admitted, TqAdmittedQuote)
    assert admitted.instrument.reference_id == "DCE.I2701"
    assert admitted.grant_content_sha256 == granted.content_sha256
    assert admitted.purpose is SnapshotPurpose.EXECUTION
    assert not hasattr(admitted, "order")


def test_use_scope_is_exact_by_source_variety_and_pit() -> None:
    granted = _grant(TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)
    assert _admit(replace(granted, varieties=frozenset(("SHFE.RB",)))) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "quote contract is outside granted variety scope"
    )
    assert _admit(granted, fact=replace(_fact(), source_ref="other-source")) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "quote source differs from grant"
    )
    assert _admit(granted, as_of=_AT + timedelta(days=1)) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "TqSdk source-use grant is not PIT effective"
    )
    assert _admit(granted, as_of=_AT + timedelta(milliseconds=500)) == Failure(
        ReasonCode.DATA_FUTURE, "quote was not available at as_of"
    )


def test_raw_retention_and_export_need_separate_rights() -> None:
    granted = _grant(TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)
    assert _admit(granted, retain_raw=True) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "raw quote retention is not granted"
    )
    assert _admit(granted, report_export=True) == Failure(
        ReasonCode.DATA_PURPOSE_DENIED, "quote report export is not granted"
    )
    assert isinstance(
        _admit(replace(granted, allowed_uses=granted.allowed_uses | {TqUse.LOCAL_RAW_RETENTION}), retain_raw=True),
        TqAdmittedQuote,
    )


def test_invalid_grant_cannot_self_authorize() -> None:
    granted = _grant(TqUse.RESEARCH)
    with pytest.raises(ValueError, match="evidence SHA-256"):
        replace(granted, evidence_sha256="not-a-digest")
    with pytest.raises(ValueError, match="local environment"):
        replace(granted, environment="REMOTE")
    with pytest.raises(ValueError, match="variety"):
        replace(granted, varieties=frozenset(("DCE.I2701",)))


def test_read_batch_has_no_implicit_grant_and_rejects_ambiguous_source_terms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_read(symbols: tuple[str, ...], **_kwargs: object) -> tuple[TqQuoteFact, ...]:
        calls.append(symbols)
        return (_fact(),)

    monkeypatch.setattr("futures_agent_os.adapters.tqsdk_use_admission.read_tq_quotes", fake_read)
    registry = build_tq_instrument_registry((_candidate(),))
    at = RecordedAt.from_datetime(_AT + timedelta(seconds=2))
    assert read_tq_quotes_for_purpose(
        ("KQ.m@DCE.i",), registry=registry, grants=(), purpose=SnapshotPurpose.EXECUTION, as_of=at
    ) == Failure(ReasonCode.DATA_PURPOSE_DENIED, "TqSdk source-use grant is missing")
    assert calls == []
    grant = _grant(TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)
    assert read_tq_quotes_for_purpose(
        ("KQ.m@DCE.i",), registry=registry, grants=(grant, grant), purpose=SnapshotPurpose.EXECUTION, as_of=at
    ) == Failure(ReasonCode.DATA_CONFLICT, "multiple source-use grants cover the same quote")
    assert calls == [("KQ.m@DCE.i",)]
    result = read_tq_quotes_for_purpose(
        ("KQ.m@DCE.i",), registry=registry, grants=(grant,), purpose=SnapshotPurpose.EXECUTION, as_of=at
    )
    assert isinstance(result, tuple)
    assert len(result) == 1 and isinstance(result[0], TqAdmittedQuote)
