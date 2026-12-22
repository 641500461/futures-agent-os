"""Exact multi-market runtime capacity and operator hours preserve owner gates."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from futures_agent_os.adapters.internal_deployment import installed_scheduler
from futures_agent_os.adapters.main_market_evidence import MainMarketDatasetCache
from futures_agent_os.agent_orchestration.internal_runtime import InternalOwner
from futures_agent_os.agent_orchestration.simulation_watch_window import WINDOW, new_open_allowed
from futures_agent_os.shared_kernel import EntityId

INSTRUMENTS = (
    "DCE.LH2701",
    "DCE.I2701",
    "SHFE.AU2702",
    "SHFE.CU2701",
    "SHFE.FU2701",
    "DCE.PP2701",
    "DCE.M2701",
    "DCE.Y2701",
    "DCE.C2701",
    "CZCE.CF701",
)
AT = datetime(2026, 12, 9, 14, 59, tzinfo=UTC)


def snapshot(instrument, sequence):
    return SimpleNamespace(
        snapshot_id=f"{instrument}-{sequence}",
        rule_resolution=SimpleNamespace(rule=SimpleNamespace(instrument=SimpleNamespace(reference_id=instrument))),
    )


def test_dataset_capacity_reserves_three_windows_per_market_under_concurrent_quotes():
    cache = MainMarketDatasetCache(INSTRUMENTS)
    for instrument in INSTRUMENTS:
        cache.record(snapshot(instrument, 0), ())
    for i in range(100):
        cache.record(snapshot(INSTRUMENTS[0], i), ())
    for instrument in INSTRUMENTS[1:]:
        assert f"{instrument}-0" in cache  # busy LH cannot evict other current lineages

    def publish(instrument):
        for i in range(100):
            cache.record(snapshot(instrument, i), ())

    with ThreadPoolExecutor(max_workers=10) as executor:
        list(executor.map(publish, INSTRUMENTS))
    assert len(cache) == 30
    for instrument in INSTRUMENTS:
        assert f"{instrument}-99" in cache
        assert f"{instrument}-96" not in cache
    with pytest.raises(ValueError, match="OUTSIDE_SCOPE"):
        cache.record(snapshot("SHFE.RB2705", 1), ())


def test_ten_installed_schedulers_preserve_exact_scope_and_watch_config(tmp_path, monkeypatch):
    config = {
        "schema_version": "arch007-installed-runtime/2",
        "real_routing_enabled": False,
        "instruments": list(INSTRUMENTS),
        "decision_scope": "main-lh-i-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "new_open_watch_window": WINDOW,
    }
    path = tmp_path / "installed.json"
    path.write_text(json.dumps(config))
    seen = []

    def build(engine, config, *args, **kwargs):
        seen.append(config)
        return SimpleNamespace(instrument=config["instrument"])

    monkeypatch.setattr("futures_agent_os.adapters.internal_deployment._installed_scheduler_from_config", build)
    group = installed_scheduler(None, path, None, None, calendar_events=object(), market_projection=object())
    assert len(group.schedulers) == 10
    assert {item["instrument"] for item in seen} == set(INSTRUMENTS)
    assert all(
        item["decision_scope"] == "main-lh-i-simulation" and item["new_open_watch_window"] == WINDOW for item in seen
    )
    config["new_open_watch_window"] = "ALL_DAY"
    path.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="UNSUPPORTED"):
        installed_scheduler(None, path, None, None, calendar_events=object(), market_projection=object())


def test_watch_hours_bound_new_openings_without_changing_default_or_protection():
    assert new_open_allowed(WINDOW, AT)
    assert not new_open_allowed(WINDOW, AT.replace(hour=15))
    assert not new_open_allowed(WINDOW, AT.replace(hour=0, minute=59))
    assert new_open_allowed(WINDOW, AT.replace(hour=1, minute=0))
    assert new_open_allowed(None, AT.replace(hour=15))  # old installed configs keep their policy
    with pytest.raises(ValueError, match="TIMEZONE"):
        new_open_allowed(WINDOW, AT.replace(tzinfo=None))
    owner = InternalOwner.__new__(InternalOwner)
    owner.new_open_watch_window = WINDOW
    owner.plan_owner = SimpleNamespace(engine=Mock(side_effect=AssertionError("no new work after 23")))
    result = owner._decide(SimpleNamespace(), {}, AT.replace(hour=15))
    assert result["failure_code"] == "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED"


def test_plan_finishing_after_watch_cutoff_never_reaches_owner_submit(monkeypatch):
    import futures_agent_os.agent_orchestration.internal_runtime as runtime

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, *args):
            return SimpleNamespace(scalar_one=lambda: AT - timedelta(hours=1))

    engine = SimpleNamespace(connect=Connection)
    owner = InternalOwner.__new__(InternalOwner)
    owner.new_open_watch_window = WINDOW
    owner.account_id = EntityId.deterministic("simulation_account", "ten-market-test")
    owner.decision_scope = "main-lh-i-simulation"
    owner.strategy_ref = "grok-bot-discretionary-v1"
    owner.plan_owner = SimpleNamespace(engine=engine, submit=Mock(side_effect=AssertionError("late submit")))
    owner.full_phase = SimpleNamespace(
        ready=lambda **kw: True,
        run=lambda **kw: {"decision": "FULL_PLAN", "reason": "reviewed", "intent": {"opaque": "not consumed"}},
    )
    binding = {
        "account_id": owner.account_id.value,
        "decision_scope": owner.decision_scope,
        "producer_id": runtime.INTERNAL_PRODUCER,
        "config_version": "test",
        "generation": 1,
        "state": "ACTIVE",
        "updated_at": AT - timedelta(hours=2),
    }
    monkeypatch.setattr(runtime, "binding_for_strategy", lambda *args: binding)
    monkeypatch.setattr(
        runtime, "PostgresExpertJournal", lambda *args: SimpleNamespace(get=lambda *args: None, put=lambda *args: None)
    )
    monkeypatch.setattr(runtime.ShadowOwner, "_decide", lambda *args: {"candidate_ready": True})

    class Clock:
        @staticmethod
        def now(tz):
            return AT.replace(hour=15)

        fromisoformat = datetime.fromisoformat

    monkeypatch.setattr(runtime, "datetime", Clock)
    result = owner._decide(
        SimpleNamespace(run_id=uuid4()),
        {
            "phase_start": AT.replace(hour=13).isoformat(),
            "phase_end": AT.replace(hour=18).isoformat(),
        },
        AT,
    )
    assert result["internal_runtime"]["reason"] == "OPERATOR_NEW_OPEN_WATCH_WINDOW_CLOSED"
    owner.plan_owner.submit.assert_not_called()


def test_explicit_multi_market_quote_retry_and_warmup_keep_pair_defaults():
    path = Path(__file__).resolve().parents[2] / "scripts/run_live_event_pilot.py"
    spec = importlib.util.spec_from_file_location("ten_market_entry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    pair = {
        "decision_scope": "main-lh-i-simulation",
        "instruments": list(INSTRUMENTS[:2]),
        "real_routing_enabled": False,
    }
    assert module.opening_schedule_delay_seconds(pair) == 90
    assert module.small_future_quote_retry_enabled(pair) is True
    ten = {
        **pair,
        "instruments": list(INSTRUMENTS),
        "opening_schedule_delay_seconds": 90,
        "retry_small_future_quotes": True,
    }
    assert module.opening_schedule_delay_seconds(ten) == 90
    assert module.small_future_quote_retry_enabled(ten) is True
    for key, value in (
        ("opening_schedule_delay_seconds", True),
        ("retry_small_future_quotes", 1),
        ("real_routing_enabled", True),
    ):
        invalid = {**ten, key: value}
        with pytest.raises(ValueError):
            module.opening_schedule_delay_seconds(
                invalid
            ) if key == "opening_schedule_delay_seconds" else module.small_future_quote_retry_enabled(invalid)


@pytest.mark.parametrize(
    "instrument,expected",
    [
        ("CZCE.CF701", "KQ.m@CZCE.CF"),
        ("DCE.Y2705", "KQ.m@DCE.y"),
        ("SHFE.AU2702", "KQ.m@SHFE.au"),
        ("CFFEX.IF2701", "KQ.m@CFFEX.IF"),
    ],
)
def test_source_event_main_symbols_use_provider_exchange_case(monkeypatch, instrument, expected):
    from futures_agent_os.agent_orchestration.internal_runtime import InternalScheduler

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    scheduler = InternalScheduler.__new__(InternalScheduler)
    scheduler.engine = SimpleNamespace(connect=Connection)
    scheduler.instrument = instrument
    scheduler.account_id = EntityId.new("simulation_account")
    scheduler.decision_scope = "main-lh-i-simulation"
    scheduler.first_schedule_delay_seconds = 90
    phase_start = AT - timedelta(seconds=30)
    scheduler.calendar_events = lambda now: (
        SimpleNamespace(phase_start=phase_start, phase_end=AT + timedelta(hours=1), scheduled_for=phase_start),
    )
    scheduler.store = SimpleNamespace(pending_finalizations=lambda **kw: (), recoverable_runs=lambda **kw: ())
    calls = []
    scheduler.source_events = SimpleNamespace(recent=lambda **kw: calls.append(kw) or ())
    monkeypatch.setattr(
        "futures_agent_os.learning_review.live_trade_reviews.read_live_trade_reviews", lambda *args, **kw: ()
    )
    assert scheduler.tick(AT) == []
    assert calls[0]["system_symbol"] == expected
