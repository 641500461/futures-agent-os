"""Local expansion observes derived research without extending simulation authority."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json

import pytest

from futures_agent_os.adapters.research_market_monitor import (
    DerivedMonitorJournal,
    ResearchMarketMonitor,
    monitor_allocations,
)
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteFact


AT = datetime(2026, 12, 9, 6, tzinfo=UTC)
SYMBOLS = (
    "SHFE.rb2705",
    "SHFE.cu2701",
    "SHFE.ag2702",
    "SHFE.au2702",
    "SHFE.al2701",
    "SHFE.zn2701",
    "DCE.m2701",
    "DCE.c2701",
)


def config():
    return {
        "schema": "arch008-local-research-monitor/1",
        "research_only": True,
        "execution_authority": False,
        "real_routing_enabled": False,
        "allocations": [{"symbol": symbol, "actual_contract": symbol.upper()} for symbol in SYMBOLS],
    }


def fact(symbol=SYMBOLS[0], second=0, long=True):
    now = AT + timedelta(seconds=second)
    return TqQuoteFact(
        symbol,
        symbol,
        "".join(c for c in symbol.split(".")[1] if c.isalpha()).upper(),
        now,
        now,
        Decimal("12345"),
        Decimal("12340"),
        Decimal("12350"),
        Decimal("9" if long else "1"),
        Decimal("1" if long else "9"),
    )


def test_exact_eight_research_allocations_fail_closed():
    assert len(monitor_allocations(config())) == 8
    for field in ("research_only", "execution_authority", "real_routing_enabled"):
        bad = config()
        bad[field] = not bad[field]
        with pytest.raises(ValueError):
            monitor_allocations(bad)
    bad = config()
    bad["allocations"][0]["symbol"] = "KQ.m@SHFE.rb"
    with pytest.raises(ValueError):
        monitor_allocations(bad)
    bad = config()
    bad["allocations"][0] = {"symbol": "DCE.lh2701", "actual_contract": "DCE.LH2701"}
    with pytest.raises(ValueError):
        monitor_allocations(bad)


def test_monitor_all_markets_persists_only_bounded_derived_observations(tmp_path):
    monitor = ResearchMarketMonitor(config(), tmp_path, started_at=AT)
    for symbol in SYMBOLS:
        assert monitor.observe(fact(symbol))["outcome"] == "DEFER"
    health = json.loads((tmp_path / "health.json").read_text())
    assert len(health["markets"]) == 8
    assert health["execution_authority"] is False
    assert health["model_calls"] == health["simulation_orders"] == 0
    assert health["markets"]["SHFE.RB2705"]["last_observation"]["proposed_direction"] == "LONG"
    persisted = "".join(path.read_text() for path in tmp_path.iterdir())
    for forbidden in ("source_quote", "quote_window", "bid_price", "ask_price", "12340", "12350"):
        assert forbidden not in persisted
    assert monitor.observe(fact(second=61)) is None  # no duplicate observation on identical direction
    assert monitor.observe(fact(second=122, long=False))["outcome"] == "DEFER"
    restarted = ResearchMarketMonitor(config(), tmp_path, started_at=AT + timedelta(seconds=123))
    assert restarted.observe(fact(second=124, long=False)) is None
    with pytest.raises(ValueError, match="UNALLOCATED"):
        monitor.observe(fact("DCE.lh2701", second=200))


def test_derived_journal_retention_and_source_status_are_bounded(tmp_path):
    monitor = ResearchMarketMonitor(config(), tmp_path, started_at=AT)
    monitor.pilot.journal = DerivedMonitorJournal(tmp_path / "observations.json", limit=8)
    for i in range(12):
        monitor.observe(fact(second=61 * i, long=i % 2 == 0))
    events = json.loads((tmp_path / "observations.json").read_text())["events"]
    assert len(events) == 8
    assert events[0]["event_at"] == (AT + timedelta(seconds=244)).isoformat()
    monitor.source_status(SYMBOLS[0], "WAITING_FOR_SOURCE", AT + timedelta(seconds=800))
    health = json.loads((tmp_path / "health.json").read_text())
    assert health["markets"]["SHFE.RB2705"]["source_status"] == "WAITING_FOR_SOURCE"
    assert health["markets"]["SHFE.RB2705"]["source_time"] != health["updated_at"]
    bad = deepcopy(config())
    bad["allocations"][0]["actual_contract"] = "SHFE.RB2701"
    with pytest.raises(ValueError):
        monitor_allocations(bad)


def test_research_only_source_grant_is_explicit_opt_in():
    from futures_agent_os.adapters.tqsdk_ram_stream import research_grant_for
    from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
    from futures_agent_os.shared_kernel import RecordedAt
    from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError

    grant = TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset(("SHFE.RB",)),
        frozenset((TqUse.RESEARCH,)),
        "operator-reviewed-source",
        "a" * 64,
        RecordedAt.from_datetime(AT - timedelta(days=1)),
        RecordedAt.from_datetime(AT + timedelta(days=1)),
        False,
        "LOCAL_ONLY",
    )
    with pytest.raises(TqQuoteError, match="retention"):
        research_grant_for(SYMBOLS[0], (grant,), AT)
    assert research_grant_for(SYMBOLS[0], (grant,), AT, retain_source_evidence=False) is grant


def test_monitor_skips_per_quote_health_flush_and_restores_prior_observation(tmp_path):
    monitor = ResearchMarketMonitor(config(), tmp_path, started_at=AT)
    monitor.observe(fact())
    original = (tmp_path / "health.json").read_bytes()
    monitor.observe(fact(second=1))
    assert (tmp_path / "health.json").read_bytes() == original
    monitor.write_health(AT + timedelta(seconds=10))
    assert json.loads((tmp_path / "health.json").read_text())["markets"]["SHFE.RB2705"]["accepted_updates"] == 2
    restarted = ResearchMarketMonitor(config(), tmp_path, started_at=AT + timedelta(seconds=11))
    state = json.loads((tmp_path / "health.json").read_text())["markets"]["SHFE.RB2705"]
    assert state["source_status"] == "WAITING_FOR_SOURCE"
    assert state["last_observation"]["observed_at"] == AT.isoformat()
    assert restarted.observe(fact(second=12)) is None


def test_beijing_watch_window_pins_day_cutoff_and_quiet_boundaries():
    from futures_agent_os.adapters.research_market_monitor import local_watch_cutoff

    assert local_watch_cutoff(datetime(2026, 12, 9, 0, 59, 59, tzinfo=UTC)) is None
    cutoff = local_watch_cutoff(datetime(2026, 12, 9, 1, tzinfo=UTC))
    assert cutoff == datetime(2026, 12, 9, 15, tzinfo=UTC)
    assert local_watch_cutoff(datetime(2026, 12, 9, 14, 59, 59, tzinfo=UTC)) == cutoff
    assert local_watch_cutoff(datetime(2026, 12, 9, 15, tzinfo=UTC)) is None
    assert local_watch_cutoff(datetime(2026, 12, 9, 20, tzinfo=UTC)) is None
    assert local_watch_cutoff(datetime(2026, 12, 12, 6, tzinfo=UTC)) is None
    assert local_watch_cutoff(datetime(2026, 12, 13, 6, tzinfo=UTC)) is None
    # An already-running session cannot continue because tomorrow has a new window.
    assert datetime(2026, 12, 10, 1, tzinfo=UTC) >= cutoff
    with pytest.raises(ValueError, match="TIMEZONE"):
        local_watch_cutoff(datetime(2026, 12, 9, 10))


def test_quiet_entry_exits_before_loading_credentials_or_provider(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    from unittest.mock import Mock

    path = Path(__file__).resolve().parents[2] / "scripts/run_research_market_monitor.py"
    spec = importlib.util.spec_from_file_location("research_monitor_entry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config()))
    state = tmp_path / "state"
    monkeypatch.setattr(
        "sys.argv",
        [
            str(path),
            "--config",
            str(config_path),
            "--state-directory",
            str(state),
            "--credentials-file",
            str(tmp_path / "absent-secret"),
            "--grant-file",
            str(tmp_path / "absent-grant"),
        ],
    )
    credentials = Mock(side_effect=AssertionError("credentials must not be read"))
    provider = Mock(side_effect=AssertionError("network must not be connected"))
    monkeypatch.setattr(module, "load_tq_credentials", credentials)
    monkeypatch.setattr(module, "stream_tq_research_quotes", provider)
    monkeypatch.setattr(module, "local_watch_cutoff", lambda now: None)
    assert module.main() == 0
    credentials.assert_not_called()
    provider.assert_not_called()
    assert json.loads((state / "health.json").read_text())["status"] == "QUIET_HOURS"


DIVERSE_SYMBOLS = (
    "SHFE.au2702",
    "SHFE.cu2701",
    "SHFE.fu2701",
    "DCE.pp2701",
    "DCE.m2701",
    "DCE.y2701",
    "DCE.c2701",
    "CZCE.CF701",
)


def diverse_config(symbols=DIVERSE_SYMBOLS):
    result = config()
    result["allocations"] = [{"symbol": symbol, "actual_contract": symbol.upper()} for symbol in symbols]
    return result


def test_config_owned_diverse_universe_accepts_czce_and_research_fallbacks(tmp_path):
    assert len(monitor_allocations(config())) == 8  # original allocation remains valid
    assert monitor_allocations(diverse_config())["CZCE.CF701"] == "CZCE.CF701"
    fallback = list(DIVERSE_SYMBOLS)
    fallback[2] = "SHFE.bu2701"
    fallback[-1] = "CZCE.SR701"
    assert len(monitor_allocations(diverse_config(fallback))) == 8
    monitor = ResearchMarketMonitor(diverse_config(), tmp_path, started_at=AT)
    for symbol in DIVERSE_SYMBOLS:
        assert monitor.observe(fact(symbol))["outcome"] == "DEFER"
    health = json.loads((tmp_path / "health.json").read_text())
    assert set(health["markets"]) == {symbol.upper() for symbol in DIVERSE_SYMBOLS}
    assert health["execution_authority"] is False
    persisted = (tmp_path / "observations.json").read_text()
    assert "source_quote" not in persisted and "quote_window" not in persisted


@pytest.mark.parametrize(
    "replacement",
    [
        "DCE.lh2703",
        "DCE.i2705",
        "SHFE.au2706",
        "CZCE.CF2701",
        "CZCE.CF713",
        "SHFE.fu701",
        "DCE.pp2700",
        "KQ.m@CZCE.CF",
        "UNKNOWN.fu2701",
    ],
)
def test_diverse_universe_rejects_simulation_overlap_duplicate_variety_and_bad_delivery(replacement):
    symbols = list(DIVERSE_SYMBOLS)
    symbols[2] = replacement
    with pytest.raises(ValueError):
        monitor_allocations(diverse_config(symbols))


def test_diverse_source_still_requires_each_exact_research_grant_before_network():
    from futures_agent_os.adapters.tqsdk_ram_stream import stream_tq_research_quotes
    from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
    from futures_agent_os.shared_kernel import RecordedAt
    from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError
    from unittest.mock import Mock

    now = datetime.now(UTC)
    partial = TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset(("SHFE.AU", "SHFE.CU", "SHFE.FU", "DCE.PP", "DCE.M", "DCE.Y", "DCE.C")),
        frozenset((TqUse.RESEARCH,)),
        "operator-reviewed-source",
        "a" * 64,
        RecordedAt.from_datetime(now - timedelta(days=1)),
        RecordedAt.from_datetime(now + timedelta(days=1)),
        False,
        "LOCAL_ONLY",
    )
    provider = Mock(side_effect=AssertionError("unadmitted universe must not connect"))
    with pytest.raises(TqQuoteError, match="exactly one source grant"):
        stream_tq_research_quotes(
            DIVERSE_SYMBOLS,
            grants=(partial,),
            on_quote=lambda fact: None,
            retain_source_evidence=False,
            account="test",
            password="test",
            api_factory=provider,
        )
    provider.assert_not_called()
