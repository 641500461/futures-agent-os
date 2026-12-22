"""The real Q2/Q4 path can qualify a bounded window without file writes."""

from dataclasses import replace
from datetime import time, timedelta
from decimal import Decimal

import pytest

from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_ram_snapshot import RamExecutionSnapshots
from futures_agent_os.adapters.tqsdk_session_status import observed_open_calendar
from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    OffsetRules,
    SnapshotPurpose,
    TradingSession,
    contract_rule_registry_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId
from test_local_008_tqsdk_calendar_release import _candidate
from test_local_008_tqsdk_pit_dataset import _fixture


def inputs():
    admitted, grant, rule = _fixture()
    rule = replace(
        rule, sessions=(TradingSession("SYNTHETIC_DAY", time(9), time(16)),), offset_rules=OffsetRules(True, True, True)
    )
    digest = contract_rule_registry_content_sha256((rule,))
    rules = ContractRuleRegistry(EntityId.deterministic("contract_rule_registry", digest), 1, (rule,), digest)
    builder = RamExecutionSnapshots(
        registry=build_tq_instrument_registry((_candidate(),)), rules=rules, grants=(grant,)
    )
    fact = replace(
        admitted.fact,
        lower_limit=Decimal("650"),
        upper_limit=Decimal("750"),
        price_tick=Decimal("0.5"),
        trading_time={"day": (("09:00:00", "16:00:00"),), "night": ()},
    )
    return builder, fact, rule.instrument.variety


def test_ram_qualification_reuses_q4_and_never_constructs_disk_store(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("ordinary quote qualification opened disk storage")

    monkeypatch.setattr("futures_agent_os.adapters.tqsdk_pit_dataset.LocalFileDataStore", forbidden)
    monkeypatch.setattr("futures_agent_os.adapters.tqsdk_quote_quality.LocalFileDataStore", forbidden)
    builder, fact, variety = inputs()
    result = None
    for offset in range(9):
        sample = replace(
            fact,
            source_time=fact.source_time + timedelta(seconds=offset),
            acquired_at=fact.acquired_at + timedelta(seconds=offset),
        )
        result = builder.observe(sample, calendar=observed_open_calendar(sample, variety))
        if offset < 2:
            assert result is None
    assert result is not None
    assert result.eligible_for(SnapshotPurpose.EXECUTION) is None
    assert result.dataset_manifest.quality.level.value == "Q4_EXECUTION"
    assert len(builder._facts["DCE.I2701"]) == 3
    assert len(builder.last_datasets) == 9
    assert result.dynamic_price_limit_context is not None
    result.dynamic_price_limit_context.validate_quote_window(result.dataset_manifest)
    assert all(dataset.manifest.content_hash for dataset in builder.last_datasets)


def test_ram_qualification_refuses_stale_gap_and_changed_intraday_limits():
    builder, fact, variety = inputs()
    for offset in (0, 1):
        sample = replace(
            fact,
            source_time=fact.source_time + timedelta(seconds=offset),
            acquired_at=fact.acquired_at + timedelta(seconds=offset),
        )
        assert builder.observe(sample, calendar=observed_open_calendar(sample, variety)) is None
    sample = replace(
        fact, source_time=fact.source_time + timedelta(seconds=20), acquired_at=fact.acquired_at + timedelta(seconds=20)
    )
    with pytest.raises(ValueError, match="source gap"):
        builder.observe(sample, calendar=observed_open_calendar(sample, variety))
    changed = replace(
        sample,
        lower_limit=Decimal("640"),
        source_time=sample.source_time + timedelta(seconds=1),
        acquired_at=sample.acquired_at + timedelta(seconds=1),
    )
    with pytest.raises(ValueError, match="same-day limits"):
        builder.observe(changed, calendar=observed_open_calendar(changed, variety))


def test_ram_daily_context_keeps_next_session_economics_without_future_bounds():
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import TqTradingDays
    from futures_agent_os.accounting_settlement.persistent_simulation import _require_next_session_protection

    builder, fact, variety = inputs()
    calendar_source = TqTradingDays(
        (
            (date(2026, 9, 18), True),
            (date(2026, 9, 19), False),
            (date(2026, 9, 20), False),
            (date(2026, 9, 21), True),
        ),
        fact.acquired_at - timedelta(seconds=1),
    )
    result = None
    for offset in range(6):
        sample = replace(
            fact,
            source_time=fact.source_time + timedelta(seconds=offset),
            acquired_at=fact.acquired_at + timedelta(seconds=offset),
        )
        calendar = observed_open_calendar(sample, variety, trading_days=calendar_source)
        result = builder.observe(sample, calendar=calendar)
    assert result is not None
    _require_next_session_protection(result)
    context = result.dynamic_price_limit_context
    assert context is not None
    assert context.fact.trading_date.value == date(2026, 9, 18)
    assert context.derived_rule().effective.effective_until.value == date(2026, 9, 19)
    assert (
        context.reviewed_rule_for(type(context.fact.trading_date).parse("2026-09-21"), result.as_of).multiplier
        == result.rule_resolution.rule.multiplier
    )


def test_ram_daily_fact_identity_survives_restart_from_committed_source():
    import json

    builder, fact, variety = inputs()
    original = None
    for offset in range(3):
        sample = replace(
            fact,
            source_time=fact.source_time + timedelta(seconds=offset),
            acquired_at=fact.acquired_at + timedelta(seconds=offset),
        )
        original = builder.observe(sample, calendar=observed_open_calendar(sample, variety))
    assert original is not None
    context = original.dynamic_price_limit_context
    assert context is not None
    restarted, _, _ = inputs()
    fresh_metadata = replace(
        _candidate(),
        source_time=fact.source_time + timedelta(seconds=19),
        acquired_at=fact.acquired_at + timedelta(seconds=19),
    )
    restarted.registry = build_tq_instrument_registry((fresh_metadata,))
    restarted.seed_daily_source(json.loads(context.quote_lineage.quote_json))
    after_restart = None
    for offset in range(20, 23):
        sample = replace(
            fact,
            source_time=fact.source_time + timedelta(seconds=offset),
            acquired_at=fact.acquired_at + timedelta(seconds=offset),
        )
        after_restart = restarted.observe(sample, calendar=observed_open_calendar(sample, variety))
    assert after_restart is not None
    assert after_restart.dynamic_price_limit_context.fact == context.fact
    assert after_restart.rule_resolution.rule == original.rule_resolution.rule


def test_friday_night_daily_fact_survives_night_restart_and_monday_day():
    import json
    from datetime import date
    from futures_agent_os.adapters.tqsdk_session_status import TqTradingDays
    from futures_agent_os.shared_kernel import RecordedAt

    builder, fact, variety = inputs()
    night = replace(
        fact,
        source_time=fact.source_time.replace(hour=13),
        acquired_at=fact.acquired_at.replace(hour=13),
        trading_time={"day": (("09:00:00", "16:00:00"),), "night": (("21:00:00", "23:00:00"),)},
    )
    grants = tuple(
        replace(grant, effective_until=RecordedAt.from_datetime(grant.effective_until.value + timedelta(days=7)))
        for grant in builder.grants
    )
    builder.grants = grants
    dates = TqTradingDays(
        (
            (date(2026, 9, 18), True),
            (date(2026, 9, 19), False),
            (date(2026, 9, 20), False),
            (date(2026, 9, 21), True),
            (date(2026, 9, 22), True),
        ),
        night.source_time - timedelta(seconds=1),
    )
    original = None
    for offset in range(3):
        sample = replace(
            night,
            source_time=night.source_time + timedelta(seconds=offset),
            acquired_at=night.acquired_at + timedelta(seconds=offset),
        )
        original = builder.observe(sample, calendar=observed_open_calendar(sample, variety, trading_days=dates))
    assert original is not None
    context = original.dynamic_price_limit_context
    assert context is not None and str(context.fact.trading_date) == "2026-09-21"
    payload = json.loads(context.quote_lineage.quote_json)
    unqualified, _, _ = inputs()
    with pytest.raises(ValueError, match="committed trading date"):
        unqualified.seed_daily_source(payload)
    for start in (night.source_time + timedelta(seconds=20), night.source_time.replace(day=21, hour=1)):
        restored, _, _ = inputs()
        restored.grants = grants
        restored.seed_daily_source(payload, trading_date="2026-09-21")
        result = None
        for offset in range(3):
            sample = replace(
                night, source_time=start + timedelta(seconds=offset), acquired_at=start + timedelta(seconds=offset + 1)
            )
            result = restored.observe(sample, calendar=observed_open_calendar(sample, variety, trading_days=dates))
        assert result is not None
        assert result.dynamic_price_limit_context.fact == context.fact
        assert result.rule_resolution.rule == original.rule_resolution.rule
