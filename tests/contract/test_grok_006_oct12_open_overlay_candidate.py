"""Persistent AG training OPEN is separate from dated economics and Q4 bounds."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import json
import sys

import pytest

from futures_agent_os.adapters.grok_simulation_runtime import TqCaptureSource
from futures_agent_os.adapters import grok_simulation_runtime as runtime_module
from futures_agent_os.adapters.tqsdk_calendar_roll import roll_simulation_calendar
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import load_tq_dynamic_rule_release
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.reference_market_data.dynamic_price_limits import DailyPriceLimitFact, DynamicPriceLimitContext
from futures_agent_os.shared_kernel import RecordedAt, TradingDate
from test_grok_006_october_close_only_candidate import _registry

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import run_grok_simulation_service as service  # noqa: E402

_rule_projection = service._rule_projection


_ROOT = Path(__file__).resolve().parents[2]
_V6 = _ROOT / "evidence/grok-006/candidates/shfe-ag-au-2612-2026-10-09-ag-training-dynamic-v6.json"
_V7 = _ROOT / "evidence/grok-006/candidates/shfe-ag-au-2612-continuous-training-v7.json"
_AS_OF = RecordedAt.parse("2026-10-09T20:31:00Z")
_OCT12 = TradingDate.parse("2026-10-12")


def test_v7_preserves_all_v6_economics_and_policy_and_adds_continuous_close_coverage() -> None:
    registry = _registry()
    old = load_tq_dynamic_rule_release(_V6, instrument_registry=registry, as_of=_AS_OF)
    new = load_tq_dynamic_rule_release(_V7, instrument_registry=registry, as_of=_AS_OF)
    assert new.release_version == 7
    assert new.rules[: len(old.rules)] == old.rules
    assert new.policy == old.policy
    assert new.historical_policies == old.historical_policies
    assert new.future_policies[: len(old.future_policies)] == old.future_policies
    for symbol in ("SHFE.AG2612", "SHFE.AU2612"):
        instrument = registry.resolve(symbol, _AS_OF).target
        oct12 = new.rule_for(instrument, _OCT12, _AS_OF)
        assert not oct12.offset_rules.open_allowed
        for day in ("2026-10-13", "2026-10-14", "2026-11-30", "2026-12-15"):
            future = new.rule_for(instrument, TradingDate.parse(day), _AS_OF)
            assert not future.offset_rules.open_allowed
            assert future.offset_rules.close_allowed and future.offset_rules.close_today_allowed
            assert new.policy_for(TradingDate.parse(day), _AS_OF).source_ref == "tqsdk:quote:v1"
        with pytest.raises(ValueError, match="reviewed economics"):
            new.rule_for(instrument, TradingDate.parse("2026-12-16"), _AS_OF)
    assert new.simulation_open_grants[0].instrument == "SHFE.AG2612"
    assert new.simulation_open_grants[0].max_per_proposal == Decimal(1)
    assert new.simulation_open_grants[0].max_concurrent == Decimal(1)


def test_overlay_changes_only_derived_open_permission_and_rule_identity() -> None:
    registry = _registry()
    release = load_tq_dynamic_rule_release(_V7, instrument_registry=registry, as_of=_AS_OF)
    instrument = registry.resolve("SHFE.AG2612", _AS_OF).target
    economic = release.rule_for(instrument, _OCT12, _AS_OF)
    policy = release.policy_for(_OCT12, _AS_OF)
    anchor_time = RecordedAt.parse("2026-10-09T13:01:00Z")
    fact = DailyPriceLimitFact.freeze(
        instrument="SHFE.AG2612",
        trading_date=_OCT12,
        lower=Decimal("7000"),
        upper=Decimal("9000"),
        source_time=anchor_time,
        acquired_at=anchor_time,
        source_quote_sha256="a" * 64,
        source_ref="tqsdk:quote:v1",
        policy_sha256=policy.content_sha256,
        economic_sha256=economic.content_sha256,
    )
    original = DynamicPriceLimitContext(policy, economic, fact).derived_rule()
    grant = release.open_grant_for(instrument, _AS_OF)
    assert grant is not None
    updated = DynamicPriceLimitContext(policy, economic, fact, simulation_open_grant=grant).derived_rule()
    assert original.rule_id != updated.rule_id
    assert not original.offset_rules.open_allowed and updated.offset_rules.open_allowed
    assert replace(updated, rule_id=original.rule_id, offset_rules=original.offset_rules) == original
    assert fact.economic_sha256 == economic.content_sha256
    assert release.open_grant_for(instrument, RecordedAt.parse("2026-10-09T20:30:01Z")) is None
    assert release.open_grant_for(instrument, RecordedAt.parse("2026-10-12T07:00:00Z")) == grant
    assert release.open_grant_for(instrument, RecordedAt.parse("2026-11-30T07:00:00Z")) == grant
    au = registry.resolve("SHFE.AU2612", _AS_OF).target
    assert release.open_grant_for(au, _AS_OF) is None


def test_continuous_grant_does_not_reopen_delivery_restricted_days() -> None:
    registry = _registry()
    release = load_tq_dynamic_rule_release(_V7, instrument_registry=registry, as_of=_AS_OF)
    instrument = registry.resolve("SHFE.AG2612", _AS_OF).target
    grant = release.open_grant_for(instrument, _AS_OF)
    assert grant is not None
    day = TradingDate.parse("2026-12-01")
    economic = release.rule_for(instrument, day, _AS_OF)
    policy = release.policy_for(day, _AS_OF)
    acquired = RecordedAt.parse("2026-12-01T01:00:00Z")
    fact = DailyPriceLimitFact.freeze(
        instrument="SHFE.AG2612",
        trading_date=day,
        lower=Decimal("7000"),
        upper=Decimal("9000"),
        source_time=acquired,
        acquired_at=acquired,
        source_quote_sha256="b" * 64,
        source_ref="tqsdk:quote:v1",
        policy_sha256=policy.content_sha256,
        economic_sha256=economic.content_sha256,
    )
    original = DynamicPriceLimitContext(policy, economic, fact).derived_rule()
    with_grant = DynamicPriceLimitContext(policy, economic, fact, simulation_open_grant=grant).derived_rule()
    assert with_grant.rule_id == original.rule_id
    assert not with_grant.offset_rules.open_allowed


def test_release_roll_keeps_old_grant_and_immutable_economics() -> None:
    registry = _registry()
    old = load_tq_dynamic_rule_release(_V6, instrument_registry=registry, as_of=_AS_OF)
    new = load_tq_dynamic_rule_release(_V7, instrument_registry=registry, as_of=_AS_OF)
    source = SimpleNamespace(symbol_contracts={"SHFE.ag2612": "SHFE.AG2612"})
    TqCaptureSource._validate_symbol_rules(source, "SHFE.ag2612", old, new)
    with pytest.raises(ValueError, match="grant|history"):
        TqCaptureSource._validate_symbol_rules(
            source, "SHFE.ag2612", new, replace(new, release_version=8, simulation_open_grants=())
        )


def test_first_per_symbol_projection_keeps_ag_grant_without_isolating_au(tmp_path: Path) -> None:
    registry = _registry()
    release = load_tq_dynamic_rule_release(_V7, instrument_registry=registry, as_of=_AS_OF)
    for symbol, contract in (("SHFE.ag2612", "SHFE.AG2612"), ("SHFE.au2612", "SHFE.AU2612")):
        path = tmp_path / f"{symbol}.json"
        path.write_text(json.dumps(_rule_projection(_V7, frozenset((contract,)))), encoding="utf-8")
        projected = load_tq_dynamic_rule_release(path, instrument_registry=registry, as_of=_AS_OF)
        source = SimpleNamespace(symbol_contracts={symbol: contract})
        TqCaptureSource._validate_symbol_rules(source, symbol, release, projected, initial_projection=True)
        TqCaptureSource._validate_symbol_rules(source, symbol, projected, projected)
        assert len(projected.simulation_open_grants) == (1 if contract == "SHFE.AG2612" else 0)


def test_empty_startup_later_lot_binds_direct_rule_and_calendar_after_main_roll(monkeypatch) -> None:
    main, direct = "KQ.m@SHFE.ag", "SHFE.ag2612"
    candidate = SimpleNamespace(requested_symbol=main, actual_contract=direct)
    startup = service.StartupCandidates((candidate,), (), ((main, candidate),))
    bindings = service.capture_symbol_candidates(startup)
    assert bindings[main] is candidate
    assert bindings[direct] is candidate
    assert "SHFE.ag2701" not in bindings
    registry = _registry()
    full = load_tq_dynamic_rule_release(_V7, instrument_registry=registry, as_of=_AS_OF)
    grant = SimpleNamespace(
        varieties=frozenset(("SHFE.AG",)),
        allowed_uses=frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION)),
        recorded_at=RecordedAt.from_datetime(_AS_OF.value - timedelta(days=1)),
        effective_until=RecordedAt.from_datetime(_AS_OF.value + timedelta(days=1)),
    )
    calendar_scopes: list[tuple[str, str]] = []

    def calendar_for(symbol: str, _as_of: RecordedAt):
        scoped = service._scoped_calendar_template(
            {"schedules": [{"variety": "SHFE.AG"}]}, frozenset((service._scope(symbol),))
        )
        calendar_scopes.append((symbol, scoped["schedules"][0]["variety"]))
        return object()

    source = TqCaptureSource(
        symbols=(main,),
        registry=registry,
        grants=(grant,),
        rule_registry=full,
        calendar_provider=lambda _as_of: object(),
        quality_policy=None,
        root=None,
        account="test",
        password="",
        clock=lambda: _AS_OF.value,
        symbol_contracts={symbol: item.actual_contract.upper() for symbol, item in bindings.items()},
        symbol_rule_loader=lambda symbol, as_of: service._load_scoped_rules(_V7, registry, (bindings[symbol],), as_of),
        symbol_calendar_provider=calendar_for,
    )
    source._snapshot_for_window = lambda window: SimpleNamespace(snapshot_id=SimpleNamespace(value=window))
    exposure: tuple[str, ...] = ()
    rolled = False
    captured: list[str] = []

    def capture(symbols, **_kwargs):
        captured.append(symbols[0])
        if rolled and symbols[0] == main:
            raise RuntimeError("main moved to another actual contract")
        return SimpleNamespace(windows=(symbols[0],))

    monkeypatch.setattr(service, "durable_exposure", lambda _engine: exposure)
    monkeypatch.setattr(runtime_module, "capture_tq_quote_windows", capture)
    protected = service.ProtectedCapture(object(), source, (main,))
    assert len(protected()) == 1
    assert source.symbols == (main,)
    exposure = ("SHFE.AG2612",)  # The owner filled one lot since the previous capture.
    assert len(protected()) == 2
    assert source.symbols == (main, direct)
    rolled = True
    assert len(protected()) == 1
    assert source.failed_symbols == (main,)
    assert captured == [main, main, direct, main, direct]
    assert calendar_scopes[-1] == (direct, "SHFE.AG")
    assert source.symbol_contracts[direct] == "SHFE.AG2612"


def test_existing_direct_startup_admission_keeps_its_own_validated_metadata() -> None:
    main, direct = "KQ.m@SHFE.ag", "SHFE.ag2612"
    main_candidate = SimpleNamespace(requested_symbol=main, actual_contract=direct)
    direct_candidate = SimpleNamespace(requested_symbol=direct, actual_contract=direct)
    startup = service.StartupCandidates((main_candidate,), (), ((main, main_candidate), (direct, direct_candidate)))
    bindings = service.capture_symbol_candidates(startup)
    assert bindings[main] is main_candidate
    assert bindings[direct] is direct_candidate


def test_rolling_calendar_has_oct12_and_oct13_sessions() -> None:
    template = {
        "schema_version": "tqsdk-trading-calendar-release-v1",
        "release_version": 1,
        "closures": [],
        "reference_events": [],
        "schedules": [
            {
                "variety": variety,
                "trading_date": "2026-10-09",
                "event_time": "2026-10-09T15:00:00+08:00",
                "version": 1,
                "revision_ref": f"{variety}:2026-10-09:template",
                "supersedes": [],
                "provenance": {},
                "sessions": [
                    {
                        "name": "NIGHT",
                        "phases": [
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-10-08T21:00:00+08:00",
                                "ends_at": "2026-10-09T02:30:00+08:00",
                            }
                        ],
                    },
                    {
                        "name": "DAY",
                        "phases": [
                            {
                                "phase": "CONTINUOUS",
                                "starts_at": "2026-10-09T09:00:00+08:00",
                                "ends_at": "2026-10-09T15:00:00+08:00",
                            }
                        ],
                    },
                ],
            }
            for variety in ("SHFE.AG", "SHFE.AU")
        ],
    }
    rolled = roll_simulation_calendar(template, now=datetime.fromisoformat("2026-10-10T02:01:00+08:00"))
    assert {(item["variety"], item["trading_date"]) for item in rolled["schedules"]} >= {
        (variety, date) for variety in ("SHFE.AG", "SHFE.AU") for date in ("2026-10-12", "2026-10-13")
    }
    oct13_ag = next(
        item for item in rolled["schedules"] if item["variety"] == "SHFE.AG" and item["trading_date"] == "2026-10-13"
    )
    assert oct13_ag["sessions"][0]["phases"][0]["starts_at"] == "2026-10-12T21:00:00+08:00"
