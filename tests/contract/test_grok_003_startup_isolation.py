"""A failed startup authority for one variety cannot erase another variety."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import json
import sys

import pytest

from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.shared_kernel import RecordedAt

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import run_grok_simulation_service as service  # noqa: E402
from test_local_008_tqsdk_rule_release import _candidate, _payload  # noqa: E402


NOW = RecordedAt.from_datetime(datetime(2026, 9, 22, 6, 0, tzinfo=UTC))
SYMBOLS = ("KQ.m@SHFE.ag", "KQ.m@SHFE.au")
TEMPLATE = {"schedules": [{"variety": "SHFE.AG"}, {"variety": "SHFE.AU"}]}


def _grant(varieties):
    return SimpleNamespace(
        varieties=frozenset(varieties),
        allowed_uses=frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION)),
        recorded_at=RecordedAt.from_datetime(NOW.value - timedelta(days=1)),
        effective_until=RecordedAt.from_datetime(NOW.value + timedelta(days=1)),
    )


def _stub_shared_validation(monkeypatch):
    monkeypatch.setattr(service, "build_tq_instrument_registry", lambda _candidates: object())
    monkeypatch.setattr(service, "roll_simulation_calendar", lambda template, now: template)
    monkeypatch.setattr(service, "load_tq_trading_calendar", lambda *_args, **_kwargs: object())


def test_missing_ag_grant_skips_its_network_metadata_but_admits_au(monkeypatch, tmp_path):
    _stub_shared_validation(monkeypatch)
    called = []

    def metadata(symbol, *_args):
        called.append(symbol)
        return SimpleNamespace(requested_symbol=symbol, actual_contract="SHFE.au2612", acquired_at=NOW.value)

    monkeypatch.setattr(service, "metadata_with_reconnect", metadata)
    monkeypatch.setattr(service, "_load_scoped_rules", lambda *_args: object())
    result = service.select_startup_candidates(
        SYMBOLS,
        (_grant(("SHFE.AU",)),),
        NOW,
        "test",
        "",
        tmp_path / "rules.json",
        TEMPLATE,
        clock=lambda: NOW.value,
    )
    assert called == ["KQ.m@SHFE.au"]
    assert tuple(item.actual_contract for item in result.candidates) == ("SHFE.au2612",)
    assert result.failed == (("KQ.m@SHFE.ag", "GRANT_UNAVAILABLE"),)


def test_grant_expiring_during_metadata_probe_blocks_only_that_symbol(monkeypatch, tmp_path):
    _stub_shared_validation(monkeypatch)
    checked_rules = []
    monkeypatch.setattr(
        service,
        "metadata_with_reconnect",
        lambda symbol, *_args: SimpleNamespace(
            requested_symbol=symbol,
            actual_contract=f"SHFE.{symbol[-2:]}2612",
            acquired_at=NOW.value,
        ),
    )
    monkeypatch.setattr(
        service,
        "_load_scoped_rules",
        lambda _path, _registry, candidates, _now: checked_rules.append(candidates[0].requested_symbol),
    )
    ag = SimpleNamespace(
        **{**vars(_grant(("SHFE.AG",))), "effective_until": RecordedAt.from_datetime(NOW.value + timedelta(seconds=1))}
    )
    au = _grant(("SHFE.AU",))
    times = iter(
        (
            NOW.value,
            NOW.value + timedelta(seconds=2),
            NOW.value + timedelta(seconds=2),
            NOW.value + timedelta(seconds=2),
        )
    )
    result = service.select_startup_candidates(
        SYMBOLS,
        (ag, au),
        NOW,
        "test",
        "",
        tmp_path / "rules.json",
        TEMPLATE,
        clock=lambda: next(times),
    )
    assert result.failed == ((SYMBOLS[0], "GRANT_UNAVAILABLE"),)
    assert tuple(item.actual_contract for item in result.candidates) == ("SHFE.au2612",)
    assert checked_rules == [SYMBOLS[1]]


@pytest.mark.parametrize("failure", ("metadata", "rule"))
def test_ag_metadata_or_rule_failure_leaves_au_startup_authority(monkeypatch, tmp_path, failure):
    _stub_shared_validation(monkeypatch)
    called = []

    def metadata(symbol, *_args):
        called.append(symbol)
        if failure == "metadata" and symbol == SYMBOLS[0]:
            raise TqQuoteError("provider metadata unavailable")
        return SimpleNamespace(
            requested_symbol=symbol, actual_contract=f"SHFE.{symbol[-2:]}2612", acquired_at=NOW.value
        )

    def rules(_path, _registry, candidates, _now):
        if failure == "rule" and candidates[0].requested_symbol == SYMBOLS[0]:
            raise ValueError("unreviewed AG rule")
        return object()

    monkeypatch.setattr(service, "metadata_with_reconnect", metadata)
    monkeypatch.setattr(service, "_load_scoped_rules", rules)
    result = service.select_startup_candidates(
        SYMBOLS,
        (_grant(("SHFE.AG", "SHFE.AU")),),
        NOW,
        "test",
        "",
        tmp_path / "rules.json",
        TEMPLATE,
        clock=lambda: NOW.value,
    )
    assert called == list(SYMBOLS)
    assert tuple(item.actual_contract for item in result.candidates) == ("SHFE.au2612",)
    assert result.failed == ((SYMBOLS[0], f"{failure.upper()}_UNAVAILABLE"),)


def test_recovery_checks_each_exposed_contract_and_blocks_only_failed_scope(monkeypatch):
    checked = []

    def validate(_engine, _rules, _registry, _calendar, _now, instruments):
        contract = next(iter(instruments))
        checked.append(contract)
        if contract == "SHFE.AG2612":
            raise ValueError("AG recovery authority expired")

    monkeypatch.setattr(service, "validate_recovered_dynamic_authority", validate)
    blocked = service.recovery_blocked_scopes(
        object(), object(), object(), object(), NOW, ("SHFE.AG2612", "SHFE.AU2612")
    )
    assert checked == ["SHFE.AG2612", "SHFE.AU2612"]
    assert blocked == frozenset(("SHFE.AG",))


def test_strict_scoped_loader_rejects_bad_ag_rule_and_keeps_au(monkeypatch, tmp_path):
    monkeypatch.setattr(service, "roll_simulation_calendar", lambda template, now: template)
    monkeypatch.setattr(service, "load_tq_trading_calendar", lambda *_args, **_kwargs: object())
    candidates = {
        "KQ.m@SHFE.ag": replace(_candidate(), requested_symbol="KQ.m@SHFE.ag", actual_contract="SHFE.ag2612"),
        "KQ.m@SHFE.au": replace(_candidate(), requested_symbol="KQ.m@SHFE.au", actual_contract="SHFE.au2612"),
    }
    monkeypatch.setattr(service, "metadata_with_reconnect", lambda symbol, *_args: candidates[symbol])
    good = _payload("SHFE.au2612")["rules"][0]
    bad = _payload("SHFE.ag2612")["rules"][0]
    bad.pop("fees")
    path = tmp_path / "rules.json"
    path.write_text(
        json.dumps({"schema_version": "tqsdk-contract-rule-release-v1", "release_version": 1, "rules": [bad, good]}),
        encoding="utf-8",
    )
    result = service.select_startup_candidates(
        SYMBOLS,
        (_grant(("SHFE.AG", "SHFE.AU")),),
        NOW,
        "test",
        "",
        path,
        TEMPLATE,
        clock=lambda: NOW.value,
    )
    assert tuple(item.actual_contract for item in result.candidates) == ("SHFE.au2612",)
    assert result.failed == (("KQ.m@SHFE.ag", "RULE_UNAVAILABLE"),)
    registry = service.build_tq_instrument_registry(result.candidates)
    rules = service._load_scoped_rules(path, registry, result.candidates, NOW)
    assert tuple(item.instrument.reference_id for item in rules.rules) == ("SHFE.AU2612",)
