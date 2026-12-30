"""Typed local Q4 snapshots, actual RAM ingress and on-demand Unix socket; no model/provider calls."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
import os
from pathlib import Path
import tempfile

import pytest
from test_local_008_tqsdk_calendar_release import _candidate
from test_local_008_tqsdk_pit_dataset import _fixture

from futures_agent_os.adapters.main_market_ingress import MainMarketIngress
from futures_agent_os.adapters.pilot_current_q4 import CurrentQ4Server, CurrentQ4Unavailable, fetch_pair, paired_read
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_ram_snapshot import RamExecutionSnapshots
from futures_agent_os.adapters.tqsdk_session_status import observed_open_calendar, TqTradingDays
from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    TradingSession,
    contract_rule_registry_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt

ACCOUNT = "simulation_account_00000000-0000-7636-a58b-971d39e5c4f2"
SCOPE = "main-lh-i-simulation"


def build_pair(night=False, *, missing=None, day=date(2026, 9, 21), third=False):
    base = datetime.combine(day, time(13 if night else 2, 1), UTC)
    admitted, grant, template = _fixture()
    grant = replace(
        grant,
        varieties=frozenset({"DCE.I", "DCE.LH", "DCE.M"}),
        effective_until=RecordedAt.from_datetime(base + timedelta(days=2)),
    )
    candidates = [
        replace(_candidate(), requested_symbol=f"KQ.m@DCE.{code}", actual_contract=f"DCE.{code}2701")
        for code in (("i", "lh", "m") if third else ("i", "lh"))
    ]
    registry = build_tq_instrument_registry(tuple(candidates))
    rules = []
    for candidate in candidates:
        code = candidate.actual_contract[4:-4]
        instrument = registry.resolve(candidate.actual_contract, RecordedAt.from_datetime(base)).target
        sessions = (TradingSession("DAY", time(9), time(15)),)
        if code == "i":
            sessions += (TradingSession("NIGHT", time(21), time(23)),)
        rules.append(
            replace(
                template,
                instrument=instrument,
                sessions=sessions,
                rule_id=EntityId.deterministic("contract_rule", code),
            )
        )
    digest = contract_rule_registry_content_sha256(tuple(rules))
    release = ContractRuleRegistry(EntityId.deterministic("contract_rule_registry", digest), 2, tuple(rules), digest)
    ram = RamExecutionSnapshots(registry=registry, rules=release, grants=(grant,), maximum_contracts=len(candidates))
    ingress = MainMarketIngress(
        account_id=ACCOUNT, decision_scope=SCOPE, instruments=tuple(rule.instrument.reference_id for rule in rules)
    )
    days = TqTradingDays(((day, True), (day + timedelta(days=1), True)), base - timedelta(seconds=1))
    for candidate, rule in zip(candidates, rules, strict=True):
        instrument = rule.instrument.reference_id
        if instrument == missing or (night and instrument == "DCE.LH2701"):
            continue
        code = instrument[4:-4]
        for offset in range(3):
            event = base + timedelta(seconds=offset)
            sample = replace(
                admitted.fact,
                requested_symbol=candidate.requested_symbol,
                actual_contract=candidate.actual_contract,
                variety=code,
                source_time=event,
                acquired_at=event + timedelta(milliseconds=250),
                lower_limit=Decimal("650"),
                upper_limit=Decimal("750"),
                price_tick=Decimal("0.5"),
                trading_time={
                    "day": (("09:00:00", "15:00:00"),),
                    "night": (("21:00:00", "23:00:00"),) if code == "I" else (),
                },
            )
            result = ram.observe(
                sample, calendar=observed_open_calendar(sample, rule.instrument.variety, trading_days=days)
            )
        assert result is not None
        ingress.publish(result)
    return ingress, release, base + timedelta(seconds=3)


def test_day_requires_both_and_preserves_source_times():
    ingress, release, now = build_pair()
    first = paired_read(ingress, "fixture", release, now)
    second = paired_read(ingress, "fixture", release, now + timedelta(seconds=1))
    assert first["sources"] == second["sources"] and first["cutoff"] != second["cutoff"]
    assert [r["instrument"] for r in first["sources"]] == ["DCE.I2701", "DCE.LH2701"]
    assert all(r["quality"] == "Q4_EXECUTION" for r in first["sources"])
    assert first["not_applicable"] == [] and first["execution_authority"] is False
    with pytest.raises(CurrentQ4Unavailable):
        paired_read(ingress, "fixture", release, now + timedelta(seconds=32))
    partial, _, _ = build_pair(missing="DCE.LH2701")
    with pytest.raises(CurrentQ4Unavailable):
        paired_read(partial, "fixture", release, now)


def test_observed_night_certifies_iron_only_and_reports_governed_lh_exclusion():
    ingress, release, now = build_pair(night=True)
    proof = paired_read(ingress, "fixture", release, now)
    assert len(proof["sources"]) == 1
    assert proof["sources"][0]["trading_date"] == "2026-09-22"
    assert proof["sources"][0]["instrument"] == "DCE.I2701"
    assert proof["not_applicable"][0]["reason"] == "NOT_APPLICABLE_NO_SCHEDULED_NIGHT_SESSION"
    assert proof["not_applicable"][0]["instrument"] == "DCE.LH2701"
    with pytest.raises(CurrentQ4Unavailable):
        paired_read(ingress, "fixture", release, now + timedelta(hours=2))


def test_socket_is_one_local_read_and_removes_its_path(monkeypatch):
    import futures_agent_os.adapters.pilot_current_q4 as module

    ingress, release, now = build_pair()

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(module, "datetime", FixtureClock)
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:

        def status():
            return {s: {"thread_alive": True, "error_present": False} for s in ingress.instruments}

        server = CurrentQ4Server.start(Path(temp), ingress, "fixture", release, status)
        try:
            assert fetch_pair(Path(temp), os.getpid()) == {
                **paired_read(ingress, "fixture", release, now),
                "schedulers": status(),
            }
            assert list(Path(temp).iterdir()) == [server.path]
        finally:
            server.close()
        assert not list(Path(temp).iterdir())


def test_third_configured_contract_is_required_and_certified():
    ingress, release, now = build_pair(third=True)
    proof = paired_read(ingress, "third", release, now)
    assert [row["instrument"] for row in proof["sources"]] == ["DCE.I2701", "DCE.LH2701", "DCE.M2701"]
    assert proof["not_applicable"] == []
    missing, release, now = build_pair(third=True, missing="DCE.M2701")
    with pytest.raises(CurrentQ4Unavailable, match="REQUIRED_CURRENT_SNAPSHOTS_MISSING"):
        paired_read(missing, "third", release, now)


@pytest.mark.parametrize("fault", ("future_acquisition", "wrong_trading_date", "overnight_period"))
def test_missing_source_exclusion_requires_visible_dated_inactive_rules(fault):
    from futures_agent_os.reference_market_data import RuleEffectiveInterval
    from futures_agent_os.shared_kernel import TradingDate

    ingress, release, now = build_pair(night=True)
    original = next(rule for rule in release.rules if rule.instrument.reference_id == "DCE.LH2701")
    if fault == "future_acquisition":
        changed = replace(
            original,
            provenance=replace(original.provenance, acquired_at=RecordedAt.from_datetime(now + timedelta(seconds=1))),
        )
    elif fault == "wrong_trading_date":
        changed = replace(original, effective=RuleEffectiveInterval(TradingDate.parse("2026-09-23")))
    else:
        changed = replace(original, sessions=(*original.sessions, TradingSession("OVERNIGHT", time(21), time(2))))
    rules = tuple(changed if rule is original else rule for rule in release.rules)
    release = replace(release, rules=rules, expected_content_sha256=contract_rule_registry_content_sha256(rules))
    with pytest.raises(CurrentQ4Unavailable):
        paired_read(ingress, "fault", release, now)


def test_current_q4_reads_one_atomic_batch_including_missing_sources(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    ingress, release, now = build_pair(night=True)
    original = ingress._current_unlocked
    observed = []

    def lock_attempt():
        acquired = ingress._lock.acquire(blocking=False)
        if acquired:
            ingress._lock.release()
        return acquired

    with ThreadPoolExecutor(max_workers=1) as executor:

        def read(instrument, cutoff):
            # A different publisher cannot enter while any batch slot is read,
            # including the absent day-only source that receives an exclusion.
            assert executor.submit(lock_attempt).result(timeout=2) is False
            observed.append(instrument)
            return original(instrument, cutoff)

        monkeypatch.setattr(ingress, "_current_unlocked", read)
        monkeypatch.setattr(ingress, "current", lambda *_: pytest.fail("individual read used instead of batch"))
        proof = paired_read(ingress, "atomic", release, now)
    assert observed == ["DCE.I2701", "DCE.LH2701"]
    assert [row["instrument"] for row in proof["sources"]] == ["DCE.I2701"]
    assert proof["not_applicable"][0]["instrument"] == "DCE.LH2701"
