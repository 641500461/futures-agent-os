"""Bounded capture keeps healthy contracts available and reconnects failed ones."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from futures_agent_os.adapters import grok_simulation_runtime as runtime
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import DynamicRuleRelease
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteFact
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    RuleEffectiveInterval,
    contract_rule_registry_content_sha256,
    initial_acceptance_trading_calendar,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt, TradingDate
from test_market_snapshot_contracts import rule


class _Api:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


def _source(monkeypatch, fake_capture):
    now = datetime(2026, 9, 22, 6, 0, tzinfo=UTC)
    grant = SimpleNamespace(
        varieties=frozenset(("SHFE.AG", "SHFE.AU")),
        allowed_uses=frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION)),
        recorded_at=RecordedAt.from_datetime(now - timedelta(days=1)),
        effective_until=RecordedAt.from_datetime(now + timedelta(hours=1)),
    )
    source = runtime.TqCaptureSource(
        symbols=("SHFE.ag2610", "SHFE.au2610"),
        registry=None,
        grants=(grant,),
        rule_registry=SimpleNamespace(rules=()),
        calendar_provider=lambda _: None,
        quality_policy=None,
        root=None,
        account="test",
        password="",
        clock=lambda: now,
    )
    source._snapshot_for_window = lambda window: SimpleNamespace(snapshot_id=SimpleNamespace(value=window), name=window)
    monkeypatch.setattr(runtime, "capture_tq_quote_windows", fake_capture)
    return source


def test_failed_symbol_does_not_block_healthy_quote_and_reconnects(monkeypatch):
    created = []

    def capture(symbols, **kwargs):
        api = kwargs["api_factory"]("test", "test")
        api.close()
        if symbols == ("SHFE.ag2610",):
            raise RuntimeError("disconnected")
        return SimpleNamespace(windows=("healthy-au-window",))

    source = _source(monkeypatch, capture)
    source.api_factory = lambda _account, _password: created.append(_Api()) or created[-1]
    assert tuple(item.name for item in source()) == ("healthy-au-window",)
    assert source.failed_symbols == ("SHFE.ag2610",)
    assert len(created) == 2
    assert created[0].closed is True
    assert created[1].closed is False
    source.close()
    assert created[1].closed is True


def test_expired_grant_isolated_to_its_symbol_before_network_capture(monkeypatch):
    invoked = []
    outages = []

    def capture(symbols, **_kwargs):
        invoked.append(symbols)
        return SimpleNamespace(windows=("healthy-au-window",))

    source = _source(monkeypatch, capture)
    source.grants = (SimpleNamespace(**{**vars(source.grants[0]), "varieties": frozenset(("SHFE.AU",))}),)
    source.symbol_failure_handler = outages.append

    assert tuple(item.name for item in source()) == ("healthy-au-window",)
    assert invoked == [("SHFE.au2610",)]
    assert source.failed_symbols == ("SHFE.ag2610",)
    assert outages == ["SHFE.ag2610"]


def test_failed_recovery_scope_stays_subscribed_but_cannot_capture(monkeypatch):
    invoked = []
    outages = []

    def capture(symbols, **_kwargs):
        invoked.append(symbols)
        return SimpleNamespace(windows=("healthy-au-window",))

    source = _source(monkeypatch, capture)
    source.blocked_scopes = frozenset(("SHFE.AG",))
    source.symbol_failure_handler = outages.append

    assert source.symbols == ("SHFE.ag2610", "SHFE.au2610")
    assert tuple(item.name for item in source()) == ("healthy-au-window",)
    assert invoked == [("SHFE.au2610",)]
    assert source.failed_symbols == ("SHFE.ag2610",)
    assert outages == ["SHFE.ag2610"]


def test_successful_symbols_reuse_one_read_only_session(monkeypatch):
    created = []

    def capture(symbols, **kwargs):
        api = kwargs["api_factory"]("test", "test")
        api.close()
        return SimpleNamespace(windows=(symbols[0],))

    source = _source(monkeypatch, capture)
    source.api_factory = lambda _account, _password: created.append(_Api()) or created[-1]
    assert tuple(item.name for item in source()) == ("SHFE.ag2610", "SHFE.au2610")
    assert source.failed_symbols == ()
    assert len(created) == 1
    assert created[0].closed is False
    source.close()
    assert created[0].closed is True


def test_initial_symbol_projection_accepts_global_to_scoped_digest(monkeypatch):
    source = _source(monkeypatch, lambda *_args, **_kwargs: None)
    symbol = "SHFE.ag2610"
    source.symbol_contracts = {symbol: "SHFE.ag2610"}
    policy = SimpleNamespace(content_sha256="policy", effective=None)
    ag = SimpleNamespace(instrument=SimpleNamespace(reference_id="SHFE.ag2610"), content_sha256="ag")
    au = SimpleNamespace(instrument=SimpleNamespace(reference_id="SHFE.au2610"), content_sha256="au")
    global_release = DynamicRuleRelease(5, policy, (ag, au), "global")
    scoped_release = DynamicRuleRelease(5, policy, (ag,), "scoped")

    source._validate_symbol_rules(symbol, global_release, scoped_release, initial_projection=True)
    with pytest.raises(ValueError, match="rewrote reviewed history"):
        source._validate_symbol_rules(symbol, global_release, scoped_release)

    next_policy = SimpleNamespace(
        content_sha256="next-policy",
        effective=SimpleNamespace(effective_from=SimpleNamespace(value=TradingDate.parse("2026-09-24").value)),
    )
    policy = SimpleNamespace(content_sha256="policy", protection_until=TradingDate.parse("2026-09-23"))
    old_with_policy = replace(global_release, policy=policy)
    same_version_policy_roll = replace(scoped_release, policy=next_policy, historical_policies=(policy,))
    with pytest.raises(ValueError, match="rewrote reviewed history"):
        source._validate_symbol_rules(symbol, old_with_policy, same_version_policy_roll, initial_projection=True)


def test_reviewed_rule_release_refreshes_between_capture_cycles_and_rejects_rewrites(monkeypatch):
    original = replace(
        rule(), effective=RuleEffectiveInterval(TradingDate.parse("2026-08-01"), TradingDate.parse("2026-08-26"))
    )
    next_day = replace(
        original,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-26"), TradingDate.parse("2026-08-27")),
    )

    def release(version, rules):
        return ContractRuleRegistry(
            EntityId.new("contract_rule_registry"),
            version,
            rules,
            contract_rule_registry_content_sha256(rules),
        )

    initial = release(1, (original,))
    updated = release(2, (original, next_day))
    selected = []

    def capture(symbols, **kwargs):
        selected.append((symbols, kwargs["rule_resolver"] is not None))
        return SimpleNamespace(windows=(symbols[0],))

    source = _source(monkeypatch, capture)
    source.rule_registry = initial
    source.rule_loader = lambda _as_of: updated
    assert len(source()) == 2
    assert len(source.rule_registry.rules) == 2
    assert selected == [(("SHFE.ag2610",), True), (("SHFE.au2610",), True)]

    source.rule_loader = lambda _as_of: initial
    with pytest.raises(ValueError, match="rolled back"):
        source()
    assert len(selected) == 2

    source.rule_loader = lambda _as_of: release(3, (next_day,))
    with pytest.raises(ValueError, match="rewrote reviewed history"):
        source()
    assert len(selected) == 2


def test_fact_rule_selection_uses_exact_contract_and_its_trading_date(monkeypatch):
    earlier = replace(
        rule(), effective=RuleEffectiveInterval(TradingDate.parse("2026-08-01"), TradingDate.parse("2026-08-28"))
    )
    later = replace(
        earlier,
        rule_id=EntityId.new("contract_rule"),
        version=2,
        effective=RuleEffectiveInterval(TradingDate.parse("2026-08-28"), TradingDate.parse("2026-08-29")),
        price_limits=replace(
            earlier.price_limits,
            upper_limit=replace(earlier.price_limits.upper_limit, amount=Decimal("7100.0")),
        ),
    )
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"),
        2,
        (earlier, later),
        contract_rule_registry_content_sha256((earlier, later)),
    )
    source = _source(monkeypatch, lambda *_args, **_kwargs: None)
    source.registry = SimpleNamespace(resolve=lambda _instrument, _as_of: SimpleNamespace(target=earlier.instrument))
    source.rule_registry = registry
    source._capture_calendar = initial_acceptance_trading_calendar()

    def fact(stamp):
        moment = datetime.fromisoformat(stamp).astimezone(UTC)
        return TqQuoteFact(
            "SHFE.ag2606",
            "SHFE.ag2606",
            "AG",
            moment,
            moment + timedelta(seconds=1),
            Decimal("6000"),
            Decimal("5999"),
            Decimal("6001"),
            Decimal("1"),
            Decimal("1"),
        )

    assert source._rule_for_fact(fact("2026-08-25T10:00:00+08:00")) == earlier
    assert source._rule_for_fact(fact("2026-08-28T10:00:00+08:00")) == later


def test_expired_grant_closes_retained_session_before_any_network_capture(monkeypatch):
    invoked = []
    source = _source(monkeypatch, lambda *_args, **_kwargs: invoked.append(True))
    api = _Api()
    source._api = api
    source.clock = lambda: datetime(2026, 9, 22, 7, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="effective simulation/retention grant"):
        source()
    assert api.closed is True
    assert invoked == []


def test_expiry_between_symbols_cannot_open_a_replacement_session(monkeypatch):
    created = []
    invocations = []

    def capture(symbols, **kwargs):
        invocations.append(symbols)
        kwargs["api_factory"]("test", "test")
        raise RuntimeError("first feed disconnected")

    source = _source(monkeypatch, capture)
    source.api_factory = lambda _account, _password: created.append(_Api()) or created[-1]
    instants = iter(
        (
            datetime(2026, 9, 22, 6, 0, tzinfo=UTC),
            datetime(2026, 9, 22, 7, 0, tzinfo=UTC),
        )
    )
    source.clock = lambda: next(instants)
    with pytest.raises(ValueError, match="effective simulation/retention grant"):
        source()
    assert invocations == [("SHFE.ag2610",)]
    assert len(created) == 1 and created[0].closed is True
