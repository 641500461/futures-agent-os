from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from futures_agent_os.reference_market_data.event_quote_retention import (
    EventLink,
    EventQuoteJournal,
    QuoteSample,
    RollingQuoteBuffer,
)


START = datetime(2026, 11, 11, 1, tzinfo=UTC)


def _quote(second: int, *, contract: str = "DCE.lh2701") -> QuoteSample:
    at = START + timedelta(seconds=second)
    return QuoteSample(contract, at, at, {"bid": "100", "ask": "101", "volume": str(second)}, "test-source")


def _freeze(journal: EventQuoteJournal, buffer: RollingQuoteBuffer, *, event_id: str = "decision-1", second: int = 5):
    return journal.freeze(
        event_id=event_id,
        event_kind="DECISION",
        event_at=START + timedelta(seconds=second),
        actual_contract="DCE.LH2701",
        reasoning_basis={"decision": "DEFER", "reason": "no qualified strategy"},
        links=(EventLink("decision", "decision-owner:1"), EventLink("risk", "risk-owner:1")),
        buffer=buffer,
        window_before=timedelta(seconds=5),
    )


def test_ordinary_quotes_and_journal_constructor_do_no_disk_io(tmp_path: Path) -> None:
    journal = EventQuoteJournal(tmp_path / "does-not-exist" / "events.sqlite")
    buffer = RollingQuoteBuffer(started_at=START, max_samples=20)
    for i in range(1000):
        buffer.observe(_quote(i))
    assert buffer.stats()["samples"] == 20
    assert not list(tmp_path.iterdir())
    assert journal.list_events() == ()
    assert not list(tmp_path.iterdir())


def test_dedup_contract_isolation_conflict_and_out_of_order() -> None:
    buffer = RollingQuoteBuffer(started_at=START, max_contracts=2)
    assert buffer.observe(_quote(0))
    assert not buffer.observe(replace(_quote(0), available_at=START + timedelta(seconds=1)))
    assert buffer.observe(_quote(0, contract="DCE.i2701"))
    with pytest.raises(ValueError, match="conflicting"):
        buffer.observe(replace(_quote(0), values={"bid": "999"}, available_at=START + timedelta(seconds=1)))
    with pytest.raises(ValueError, match="contract.*limit"):
        buffer.observe(_quote(2, contract="DCE.lh2703"))
    buffer.observe(_quote(2))
    before = buffer.stats()
    with pytest.raises(ValueError, match="out-of-order"):
        buffer.observe(replace(_quote(1), available_at=START + timedelta(seconds=100)))
    assert buffer.stats() == before
    with pytest.raises(ValueError, match="exact futures"):
        buffer.observe(_quote(3, contract="KQ.m@DCE.lh"))


def test_count_bytes_time_and_duplicate_clock_eviction_are_bounded() -> None:
    buffer = RollingQuoteBuffer(
        started_at=START, max_samples=2, max_bytes_per_contract=600, retention=timedelta(seconds=10)
    )
    for i in range(5):
        buffer.observe(_quote(i))
    assert buffer.stats()["samples"] <= 2
    assert buffer.stats()["payload_bytes"] <= 600
    window = buffer.snapshot("DCE.lh2701", event_at=START + timedelta(seconds=4), window_before=timedelta(seconds=4))
    assert any(item["reason"] in {"COUNT_LIMIT", "BYTE_LIMIT"} for item in window["gaps"])
    assert not buffer.observe(replace(_quote(4), available_at=START + timedelta(seconds=20)))
    assert buffer.stats()["samples"] == 0
    with pytest.raises(ValueError, match="payload"):
        buffer.observe(replace(_quote(21), values={"too_large": "x" * 1000}))


def test_snapshots_exclude_future_availability_and_show_feed_restart_gaps() -> None:
    buffer = RollingQuoteBuffer(started_at=START)
    buffer.observe(_quote(0))
    buffer.observe(replace(_quote(10), available_at=START + timedelta(seconds=15)))
    window = buffer.snapshot("DCE.lh2701", event_at=START + timedelta(seconds=12), window_before=timedelta(seconds=15))
    assert len(window["quotes"]) == 1
    assert {item["reason"] for item in window["gaps"]} == {
        "BEFORE_PROCESS_START_UNOBSERVED",
        "NO_OBSERVATION_IN_INTERVAL",
    }
    restarted = RollingQuoteBuffer(started_at=START + timedelta(seconds=12))
    empty = restarted.snapshot("DCE.lh2701", event_at=START + timedelta(seconds=13), window_before=timedelta(seconds=5))
    assert empty["coverage"] == "PARTIAL" and empty["quotes"] == []
    assert empty["completeness"] == "OBSERVATIONS_ONLY_NOT_EXCHANGE_COMPLETE"


def test_immutable_event_contains_detached_reasoning_quotes_and_owner_links(tmp_path: Path) -> None:
    journal = EventQuoteJournal(tmp_path / "events.sqlite")
    buffer = RollingQuoteBuffer(started_at=START)
    values = {"bid": "100", "nested": {"ask": "101"}}
    buffer.observe(replace(_quote(1), values=values))
    values["nested"]["ask"] = "999"
    frozen = _freeze(journal, buffer)
    assert frozen["quote_window"]["quotes"][0]["values"]["nested"]["ask"] == "101"
    assert frozen["business_authority"] is False
    assert frozen["links"][0] == {"kind": "decision", "reference": "decision-owner:1"}
    assert EventQuoteJournal(journal.path).get("decision-1") == frozen
    # Retry after restart returns the original evidence rather than overwriting
    # its prior observed window with the new process's empty RAM.
    restarted = RollingQuoteBuffer(started_at=START + timedelta(seconds=100), retention=timedelta(seconds=1))
    assert _freeze(journal, restarted) == frozen
    with pytest.raises(ValueError, match="immutable event_id"):
        _freeze(journal, buffer, second=6)
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute("SELECT count(*) FROM events").fetchone()[0] == 1
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_concurrent_identical_event_retries_create_one_snapshot(tmp_path: Path) -> None:
    journal = EventQuoteJournal(tmp_path / "events.sqlite")
    buffer = RollingQuoteBuffer(started_at=START)
    buffer.observe(_quote(1))
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _freeze(journal, buffer), range(20)))
    assert all(item == results[0] for item in results)
    assert len(journal.list_events()) == 1


def test_list_events_uses_newest_event_time_not_identifier(tmp_path: Path) -> None:
    journal = EventQuoteJournal(tmp_path / "events.sqlite")
    buffer = RollingQuoteBuffer(started_at=START)
    _freeze(journal, buffer, event_id="zzz", second=5)
    _freeze(journal, buffer, event_id="aaa", second=6)
    assert journal.list_events(limit=1)[0]["event_id"] == "aaa"


def test_abrupt_writer_crash_hot_journal_recovers_existing_event(tmp_path: Path) -> None:
    journal = EventQuoteJournal(tmp_path / "events.sqlite")
    frozen = _freeze(journal, RollingQuoteBuffer(started_at=START))
    code = """import os,sqlite3,sys
c=sqlite3.connect(sys.argv[1]);c.execute("PRAGMA cache_size=1")
c.execute("BEGIN IMMEDIATE")
c.execute("UPDATE events SET payload=?",(b'x'*4000000,))
os._exit(23)
"""
    result = subprocess.run([sys.executable, "-c", code, str(journal.path)], check=False)
    assert result.returncode == 23
    assert Path(str(journal.path) + "-journal").exists()
    assert EventQuoteJournal(journal.path).get("decision-1") == frozen
    assert journal.list_events() == (frozen,)


def test_readonly_event_copy_is_readable_and_invalid_freeze_creates_nothing(tmp_path: Path) -> None:
    root = tmp_path / "events"
    journal = EventQuoteJournal(root / "events.sqlite")
    buffer = RollingQuoteBuffer(started_at=START)
    with pytest.raises(ValueError, match="window"):
        journal.freeze(
            event_id="x",
            event_kind="DECISION",
            event_at=START,
            actual_contract="DCE.I2701",
            reasoning_basis={"why": "test"},
            links=(),
            buffer=buffer,
            window_before=timedelta(0),
        )
    assert not root.exists()
    frozen = _freeze(journal, buffer)
    journal.path.chmod(0o444)
    root.chmod(0o555)
    try:
        assert journal.get("decision-1") == frozen
        assert journal.list_events() == (frozen,)
    finally:
        root.chmod(0o755)
        journal.path.chmod(0o644)


def test_event_link_and_json_payload_limits_do_not_invent_business_facts(tmp_path: Path) -> None:
    journal = EventQuoteJournal(tmp_path / "events.sqlite")
    with pytest.raises(ValueError, match="authoritative"):
        EventLink("execute_real_order", "x").to_dict()
    with pytest.raises(ValueError):
        RollingQuoteBuffer(started_at=START.replace(tzinfo=None))
    with pytest.raises(ValueError):
        RollingQuoteBuffer(started_at=START).observe(replace(_quote(0), values={"invalid": float("nan")}))
    assert not journal.path.exists()


@pytest.mark.parametrize("contract", ("DCE.m2701", "SHFE.cu2703", "CZCE.MA701", "CFFEX.IF2703", "INE.sc2703"))
def test_exact_contract_buffer_normalizes_beyond_original_pilot(contract):
    buffer = RollingQuoteBuffer(started_at=START)
    assert buffer.observe(_quote(0, contract=contract))
    result = buffer.snapshot(contract, event_at=START, window_before=timedelta(seconds=1))
    assert result["actual_contract"] == contract.upper()
    assert result["quotes"][0]["actual_contract"] == contract.upper()


@pytest.mark.parametrize(
    "contract", ("KQ.m@DCE.m", "DCE.M", "UNKNOWN.M2701", "CZCE.MA2701", "SHFE.CU701", " SHFE.cu2703", "DCE.M2701 ")
)
def test_event_quotes_reject_nonexact_or_wrong_exchange_delivery_syntax(contract):
    buffer = RollingQuoteBuffer(started_at=START)
    with pytest.raises(ValueError, match="exact futures"):
        buffer.observe(_quote(0, contract=contract))
    assert buffer.stats()["samples"] == 0
