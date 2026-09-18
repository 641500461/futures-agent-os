"""Current source identity is PIT-visible but never a complete rule release."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError
from futures_agent_os.cli import main
from futures_agent_os.reference_market_data import DominantContractReference, Instrument
from futures_agent_os.shared_kernel import Failure, RecordedAt


def _candidate(requested: str, actual: str, *, acquired_at: datetime | None = None) -> TqContractMetadataCandidate:
    at = acquired_at or datetime(2026, 9, 18, 7, 0, tzinfo=UTC)
    return TqContractMetadataCandidate(
        requested_symbol=requested,
        actual_contract=actual,
        source_time=at - timedelta(milliseconds=100),
        acquired_at=at,
        price_tick=Decimal("0.5"),
        price_decs=1,
        volume_multiple=100,
        lower_limit=Decimal("650"),
        upper_limit=Decimal("750"),
        min_limit_order_volume=1,
        expire_at=at + timedelta(days=120),
        sessions=(("day", "09:00:00", "15:00:00"),),
    )


def test_source_identity_release_resolves_actual_and_short_lived_dominant() -> None:
    candidate = _candidate("KQ.m@DCE.i", "DCE.i2701")
    registry = build_tq_instrument_registry((candidate,))
    at = RecordedAt.from_datetime(candidate.acquired_at)
    assert isinstance(registry.resolve("DCE.I2701", at).target, Instrument)
    assert isinstance(registry.resolve("DOMINANT.DCE.I", at).target, DominantContractReference)
    assert isinstance(registry.resolve_tradeable("DCE.I2701", at), Instrument)
    assert isinstance(registry.resolve_tradeable("DOMINANT.DCE.I", at), Failure)
    before = RecordedAt.from_datetime(candidate.acquired_at - timedelta(microseconds=1))
    assert isinstance(registry.resolve("DCE.I2701", before), Failure)
    after_main = RecordedAt.from_datetime(candidate.acquired_at + timedelta(seconds=60))
    assert isinstance(registry.resolve("DOMINANT.DCE.I", after_main), Failure)
    assert isinstance(registry.resolve("DCE.I2701", after_main).target, Instrument)


def test_multiple_non_ag_cu_contracts_are_content_addressed_and_pit_scoped() -> None:
    candidates = (
        _candidate("KQ.m@SHFE.rb", "SHFE.rb2701"),
        _candidate("KQ.m@DCE.i", "DCE.i2701"),
        _candidate("KQ.m@CZCE.MA", "CZCE.MA610"),
    )
    first = build_tq_instrument_registry(candidates)
    repeated = build_tq_instrument_registry(candidates)
    assert first.registry_id == repeated.registry_id
    assert first.expected_content_sha256 == repeated.expected_content_sha256
    assert len(first.aliases) == 9
    changed = build_tq_instrument_registry((replace(candidates[0], price_tick=Decimal("1")), *candidates[1:]))
    assert changed.expected_content_sha256 != first.expected_content_sha256


def test_listed_contract_does_not_fabricate_a_dominant_mapping() -> None:
    candidate = _candidate("DCE.i2701", "DCE.i2701")
    registry = build_tq_instrument_registry((candidate,))
    at = RecordedAt.from_datetime(candidate.acquired_at)
    assert isinstance(registry.resolve("DCE.I2701", at).target, Instrument)
    assert isinstance(registry.resolve("DOMINANT.DCE.I", at), Failure)


@pytest.mark.parametrize(
    "candidate",
    (
        _candidate("KQ.m@SHFE.rb", "DCE.i2701"),
        replace(_candidate("KQ.m@DCE.i", "DCE.i2701"), source_time=datetime(2026, 9, 19, tzinfo=UTC)),
        replace(_candidate("KQ.m@DCE.i", "DCE.i2701"), expire_at=datetime(2026, 9, 18, 6, tzinfo=UTC)),
    ),
)
def test_release_rejects_forged_or_impossible_candidate(candidate: TqContractMetadataCandidate) -> None:
    with pytest.raises(TqQuoteError):
        build_tq_instrument_registry((candidate,))


def test_release_rejects_duplicates_and_long_dominant_authority() -> None:
    candidate = _candidate("KQ.m@DCE.i", "DCE.i2701")
    with pytest.raises(TqQuoteError, match="unique"):
        build_tq_instrument_registry((candidate, candidate))
    with pytest.raises(TqQuoteError, match="short"):
        build_tq_instrument_registry((candidate,), main_binding_ttl=timedelta(hours=1))


def test_identity_probe_cli_is_non_authoritative(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    candidate = _candidate("KQ.m@DCE.i", "DCE.i2701")
    monkeypatch.setenv("FAO_TQSDK_ACCOUNT", "placeholder")
    monkeypatch.setenv("FAO_TQSDK_PASSWORD", "placeholder")
    monkeypatch.setattr("futures_agent_os.cli.read_tq_contract_metadata", lambda *_args, **_kwargs: candidate)
    result = main(["market-data", "identity-probe", "--symbols", "KQ.m@DCE.i"])
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "PIT_INSTRUMENT_IDENTITY_ONLY"
    assert payload["aliases"] == ["DCE.I", "DCE.I2701", "DOMINANT.DCE.I"]
    assert payload["rules_eligible"] is False
    assert payload["decision_eligible"] is False
    assert payload["execution_authority"] is False
