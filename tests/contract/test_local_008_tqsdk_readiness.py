"""Layered TqSdk readiness remains fail-closed until rights and rules exist."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

import pytest

from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_readiness import (
    REQUIRED_VARIETIES,
    assess_tq_variety_readiness,
    build_tq_three_variety_readiness,
    load_tq_source_use_grants,
)
from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
from futures_agent_os.cli import main
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.shared_kernel import RecordedAt


_AT = datetime(2026, 9, 18, 7, 0, tzinfo=UTC)


def _candidate(requested: str, actual: str) -> TqContractMetadataCandidate:
    return TqContractMetadataCandidate(
        requested,
        actual,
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


def _candidates() -> tuple[TqContractMetadataCandidate, ...]:
    return (
        _candidate("KQ.m@SHFE.rb", "SHFE.rb2701"),
        _candidate("KQ.m@DCE.i", "DCE.i2701"),
        _candidate("KQ.m@CZCE.MA", "CZCE.MA610"),
    )


def _grant(*, varieties: frozenset[str], until: datetime = _AT + timedelta(days=1)) -> TqSourceUseGrant:
    return TqSourceUseGrant(
        "tqsdk:quote:v1",
        varieties,
        frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION)),
        "evidence://test/provider-terms/v1",
        "a" * 64,
        RecordedAt.from_datetime(_AT - timedelta(minutes=1)),
        RecordedAt.from_datetime(until),
        False,
        "LOCAL_ONLY",
    )


def test_identity_without_source_rights_or_complete_rules_is_not_ready() -> None:
    reports = _candidates()
    registry = build_tq_instrument_registry(reports)
    readiness = build_tq_three_variety_readiness(
        reports,
        registry_id=str(registry.registry_id),
        registry_content_sha256=registry.expected_content_sha256,
        as_of=RecordedAt.from_datetime(_AT + timedelta(seconds=1)),
    )
    payload = readiness.to_dict()
    assert tuple(payload["required_varieties"]) == REQUIRED_VARIETIES
    assert payload["identity_ready"] is True
    assert payload["source_use_grant_present"] is False
    assert payload["rules_eligible"] is False
    assert payload["decision_eligible"] is False
    assert payload["execution_authority"] is False
    assert payload["status"] == "READINESS_FAIL_CLOSED"
    assert any(item.endswith(":source_use_grant_missing") for item in payload["blockers"])
    assert any(item.endswith(":complete_contract_rules_missing") for item in payload["blockers"])
    assert "last_price" not in json.dumps(payload)


def test_grant_scope_and_effectivity_do_not_fill_rule_gaps() -> None:
    candidate = _candidate("KQ.m@DCE.i", "DCE.i2701")
    current = _grant(varieties=frozenset(("DCE.I",)))
    report = assess_tq_variety_readiness(
        candidate, grants=(current,), as_of=RecordedAt.from_datetime(_AT + timedelta(seconds=1))
    )
    assert report.source_use_grant_present is True
    assert report.source_use_grant_effective is True
    assert report.simulation_use_granted is True
    assert report.rules_eligible is False
    assert report.decision_eligible is False

    expired = _grant(varieties=frozenset(("DCE.I",)), until=_AT - timedelta(seconds=1))
    expired_report = assess_tq_variety_readiness(
        candidate, grants=(expired,), as_of=RecordedAt.from_datetime(_AT + timedelta(seconds=1))
    )
    assert expired_report.source_use_grant_present is True
    assert expired_report.source_use_grant_effective is False
    assert "source_use_grant_not_effective" in expired_report.blockers


def test_missing_and_duplicate_varieties_fail_closed() -> None:
    one = (_candidate("KQ.m@DCE.i", "DCE.i2701"),)
    registry = build_tq_instrument_registry(one)
    missing = build_tq_three_variety_readiness(
        one,
        registry_id=str(registry.registry_id),
        registry_content_sha256=registry.expected_content_sha256,
    )
    assert missing.identity_ready is False
    assert missing.missing_varieties == ("SHFE.RB", "CZCE.MA")

    duplicate = _candidates() + (_candidate("DCE.i2705", "DCE.i2705"),)
    duplicate_registry = build_tq_instrument_registry(duplicate)
    duplicate_report = build_tq_three_variety_readiness(
        duplicate,
        registry_id=str(duplicate_registry.registry_id),
        registry_content_sha256=duplicate_registry.expected_content_sha256,
    )
    assert duplicate_report.duplicate_varieties == ("DCE.I",)
    assert duplicate_report.ready is False


def test_readiness_cli_reports_fail_closed_without_grant(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    candidates = _candidates()
    by_symbol = {item.requested_symbol: item for item in candidates}
    monkeypatch.setattr(
        "futures_agent_os.cli.read_tq_contract_metadata",
        lambda symbol, **_kwargs: by_symbol[symbol],
    )
    result = main(["market-data", "readiness", "--symbols", *by_symbol])
    assert result == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "READINESS_FAIL_CLOSED"
    assert payload["identity_ready"] is True
    assert payload["execution_authority"] is False


def test_capture_cli_loads_grant_before_any_metadata_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    def unexpected_metadata_probe(symbol: str, **_kwargs):
        raise AssertionError("metadata must not be read before the grant")

    monkeypatch.setattr("futures_agent_os.cli.read_tq_contract_metadata", unexpected_metadata_probe)
    result = main(
        [
            "market-data",
            "capture",
            "--symbols",
            "KQ.m@DCE.i",
            "--grant-file",
            str(tmp_path / "missing-grant.json"),
            "--rule-file",
            str(tmp_path / "rules.json"),
        ]
    )
    assert result == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "FileNotFoundError", "status": "FAILED_CLOSED"}


def test_grant_file_parser_rejects_non_boolean_policy_and_accepts_typed_record(tmp_path) -> None:
    path = tmp_path / "grants.json"
    path.write_text(
        json.dumps(
            {
                "grants": [
                    {
                        "source_ref": "tqsdk:quote:v1",
                        "varieties": ["DCE.I"],
                        "allowed_uses": ["SIMULATION_DECISION", "SIMULATION_EXECUTION"],
                        "evidence_ref": "evidence://terms/v1",
                        "evidence_sha256": "a" * 64,
                        "recorded_at": "2026-09-18T06:59:00Z",
                        "effective_until": "2026-09-19T00:00:00Z",
                        "redistribution_allowed": False,
                        "environment": "LOCAL_ONLY",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    grants = load_tq_source_use_grants(path)
    assert len(grants) == 1
    assert grants[0].varieties == frozenset(("DCE.I",))

    path.write_text(
        path.read_text(encoding="utf-8").replace(
            '"redistribution_allowed": false', '"redistribution_allowed": "false"'
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid TqSdk source-use grant file"):
        load_tq_source_use_grants(path)

    path.write_text('{"grants": []}', encoding="utf-8")
    with pytest.raises(ValueError, match="non-empty"):
        load_tq_source_use_grants(path)

    path.write_text(
        json.dumps(
            {
                "grants": [
                    {
                        "source_ref": "tqsdk:quote:v1",
                        "varieties": ["DCE.I"],
                        "allowed_uses": ["RESEARCH"],
                        "evidence_ref": "evidence://terms/v1",
                        "evidence_sha256": "a" * 64,
                        "recorded_at": "2026-09-18T06:59:00Z",
                        "effective_until": "2026-09-19T00:00:00Z",
                        "redistribution_allowed": False,
                        "environment": "LOCAL_ONLY",
                        "unexpected_field": "must-not-appear-here",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="grant entries"):
        load_tq_source_use_grants(path)


def test_grant_check_is_offline_and_reports_three_variety_capture_readiness(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    grant_path = tmp_path / "grant.json"
    grant_path.write_text(
        json.dumps(
            {
                "grants": [
                    {
                        "source_ref": "tqsdk:quote:v1",
                        "varieties": ["SHFE.RB", "DCE.I", "CZCE.MA"],
                        "allowed_uses": [
                            "SIMULATION_DECISION",
                            "SIMULATION_EXECUTION",
                            "LOCAL_RAW_RETENTION",
                        ],
                        "evidence_ref": "evidence://terms/v1",
                        "evidence_sha256": "b" * 64,
                        "recorded_at": "2026-09-18T06:59:00Z",
                        "effective_until": "2026-09-19T00:00:00Z",
                        "redistribution_allowed": False,
                        "environment": "LOCAL_ONLY",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "futures_agent_os.cli.load_tq_credentials",
        lambda _path: (_ for _ in ()).throw(AssertionError("offline check must not read credentials")),
    )
    monkeypatch.setattr(
        "futures_agent_os.cli.read_tq_contract_metadata",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("offline check must not connect")),
    )
    result = main(
        [
            "market-data",
            "grant-check",
            "--grant-file",
            str(grant_path),
            "--required-varieties",
            *REQUIRED_VARIETIES,
            "--at",
            "2026-09-18T07:00:00Z",
        ]
    )
    assert result == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "TQSDK_GRANT_READY_OFFLINE"
    assert payload["network_access"] is False
    assert payload["capture_ready"] is True
    assert payload["execution_authority"] is False


def test_grant_check_fail_closes_partial_variety_scope_without_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    grant_path = tmp_path / "grant.json"
    grant_path.write_text(
        json.dumps(
            {
                "grants": [
                    {
                        "source_ref": "tqsdk:quote:v1",
                        "varieties": ["DCE.I"],
                        "allowed_uses": [
                            "SIMULATION_DECISION",
                            "SIMULATION_EXECUTION",
                            "LOCAL_RAW_RETENTION",
                        ],
                        "evidence_ref": "evidence://terms/v1",
                        "evidence_sha256": "c" * 64,
                        "recorded_at": "2026-09-18T06:59:00Z",
                        "effective_until": "2026-09-19T00:00:00Z",
                        "redistribution_allowed": False,
                        "environment": "LOCAL_ONLY",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "futures_agent_os.cli.load_tq_credentials",
        lambda _path: (_ for _ in ()).throw(AssertionError("offline check must not read credentials")),
    )
    result = main(
        [
            "market-data",
            "grant-check",
            "--grant-file",
            str(grant_path),
            "--required-varieties",
            "DCE.I",
            "SHFE.RB",
            "--at",
            "2026-09-18T07:00:00Z",
        ]
    )
    assert result == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "TQSDK_GRANT_FAIL_CLOSED"
    assert payload["capture_ready"] is False
    assert payload["blockers"] == ["SHFE.RB:requires_exactly_one_effective_capture_grant"]


def test_readiness_cli_accepts_reviewed_grant_metadata_but_keeps_rule_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    candidates = _candidates()
    by_symbol = {item.requested_symbol: item for item in candidates}
    monkeypatch.setattr(
        "futures_agent_os.cli.read_tq_contract_metadata",
        lambda symbol, **_kwargs: by_symbol[symbol],
    )
    grant_path = tmp_path / "grant.json"
    grant_path.write_text(
        json.dumps(
            {
                "grants": [
                    {
                        "source_ref": "tqsdk:quote:v1",
                        "varieties": ["SHFE.RB", "DCE.I", "CZCE.MA"],
                        "allowed_uses": ["SIMULATION_DECISION", "SIMULATION_EXECUTION"],
                        "evidence_ref": "evidence://terms/v1",
                        "evidence_sha256": "b" * 64,
                        "recorded_at": "2026-09-18T06:59:00Z",
                        "effective_until": "2026-09-19T00:00:00Z",
                        "redistribution_allowed": False,
                        "environment": "LOCAL_ONLY",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = main(
        [
            "market-data",
            "readiness",
            "--symbols",
            *(c.requested_symbol for c in _candidates()),
            "--grant-file",
            str(grant_path),
        ]
    )
    assert result == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["source_use_grant_present"] is True
    assert payload["rules_eligible"] is False
    assert payload["decision_eligible"] is False


def test_readiness_cli_requires_rule_and_calendar_as_a_pair(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path
) -> None:
    candidates = _candidates()
    by_symbol = {item.requested_symbol: item for item in candidates}
    monkeypatch.setattr(
        "futures_agent_os.cli.read_tq_contract_metadata",
        lambda symbol, **_kwargs: by_symbol[symbol],
    )
    rule_path = tmp_path / "rules.json"
    rule_path.write_text("{}", encoding="utf-8")
    result = main(
        [
            "market-data",
            "readiness",
            "--symbols",
            *(c.requested_symbol for c in _candidates()),
            "--rule-file",
            str(rule_path),
        ]
    )
    assert result == 1
    assert json.loads(capsys.readouterr().out) == {"reason": "TqQuoteError", "status": "FAILED_CLOSED"}
