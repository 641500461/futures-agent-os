"""Read-only quote history against an isolated migrated PostgreSQL database."""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from futures_agent_os.adapters.grok_operator import OperatorError, OperatorPort
from futures_agent_os.cli import main


DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(
    not DATABASE_URL
    or not any(word in make_url(DATABASE_URL).database.lower() for word in ("test", "isolated", "tmp")),
    reason="requires an isolated migrated PostgreSQL test database",
)


@pytest.fixture
def db():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    try:
        yield engine
    finally:
        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            connection.execute(text("DELETE FROM fao.grok_simulation_market_mark"))
            connection.execute(text("DELETE FROM fao.grok_simulation_market_event"))
        engine.dispose()


def _mark(
    connection,
    instrument: str,
    day: date,
    when: datetime,
    bid: str,
    ask: str,
    *,
    processed_at: datetime | None = None,
) -> None:
    snapshot = uuid4()
    observation = uuid4()
    connection.execute(
        text("""INSERT INTO fao.grok_simulation_market_event
        (snapshot_id,snapshot_sha256,observation_id,observation_sha256,instrument,event_time,
        available_time,processed_at,source_ref,status,reason)
        VALUES (:id,:hash,:observation,:hash,:instrument,:when,:when,:processed,'isolated-test','CONSUMED','QUALIFIED')"""),
        {
            "id": snapshot,
            "observation": observation,
            "hash": "a" * 64,
            "instrument": instrument,
            "when": when,
            "processed": processed_at or when,
        },
    )
    connection.execute(
        text("""INSERT INTO fao.grok_simulation_market_mark
        (snapshot_id,instrument,trading_date,as_of,bid_price,ask_price)
        VALUES (:id,:instrument,:day,:when,:bid,:ask)"""),
        {"id": snapshot, "instrument": instrument, "day": day, "when": when, "bid": bid, "ask": ask},
    )


def test_history_exact_contract_day_cutoff_proxy_and_bounded_records(db):
    base = datetime(2026, 10, 8, 13, 0, tzinfo=UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=1), "100", "102")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=2), "104", "106")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=11), "98", "100")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 10), base + timedelta(minutes=12), "999", "1001")
        _mark(connection, "SHFE.AU2612", date(2026, 10, 9), base + timedelta(minutes=3), "888", "890")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=16), "200", "202")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        result = OperatorPort().market_history(
            connection,
            instrument="SHFE.AG2612",
            trading_date="2026-10-09",
            as_of=(base + timedelta(minutes=15)).isoformat(),
            lookback_minutes=15,
            max_records=2,
        )["result"]
        assert result["sample_count"] == 3
        assert result["execution_authority"] is False
        assert result["aggregation"] == "sampled_quote_midpoint_ohlc_proxy"
        assert result["is_trade_bar"] is False
        assert result["has_volume_or_open_interest"] is False
        assert result["five_minute_midpoint_proxy"][0]["midpoint_open"] == "101"
        assert result["five_minute_midpoint_proxy"][0]["midpoint_high"] == "105"
        assert result["five_minute_midpoint_proxy"][0]["midpoint_close"] == "105"
        assert result["five_minute_midpoint_proxy"][1]["midpoint_low"] == "99"
        assert result["coverage"]["five_minute_buckets"] == 3  # no phantom bucket at exact cutoff
        assert result["coverage"]["empty_bucket_starts"] == [(base + timedelta(minutes=5)).isoformat()]
        assert len(result["records"]) == 2 and result["records_truncated"] is True
        assert result["records"][-1]["midpoint"] == "99"
        with pytest.raises(OperatorError, match="exact listed"):
            OperatorPort().market_history(connection, instrument="KQ.m@SHFE.ag")
        with pytest.raises(OperatorError, match="5-360"):
            OperatorPort().market_history(connection, instrument="SHFE.AG2612", lookback_minutes=361)
        with pytest.raises(OperatorError, match="timezone-aware"):
            OperatorPort().market_history(connection, instrument="SHFE.AG2612", as_of="2026-10-08T13:15:00")


def test_cli_history_empty_window_still_has_coverage_and_no_authority(db, capsys, monkeypatch):
    assert DATABASE_URL
    monkeypatch.setenv("FAO_DATABASE_URL", DATABASE_URL)
    code = main(
        [
            "operator",
            "market",
            "history",
            "--instrument",
            "SHFE.AG2612",
            "--as-of",
            "2026-10-08T13:15:00+00:00",
            "--lookback-minutes",
            "5",
        ]
    )
    assert code == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["protocol_version"] == "grok-operator-v1"
    assert envelope["result"]["sample_count"] == 0
    assert envelope["result"]["trading_date"] is None
    assert envelope["result"]["execution_authority"] is False


def test_history_cutoff_boundaries_auto_day_and_consumption_time(db):
    base = datetime(2026, 10, 8, 13, 0, tzinfo=UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base, "10", "12")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=2), "20", "22")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=2), "24", "26")
        _mark(
            connection,
            "SHFE.AG2612",
            date(2026, 10, 9),
            base + timedelta(minutes=3),
            "30",
            "32",
            processed_at=base + timedelta(minutes=6),
        )
        _mark(connection, "SHFE.AG2612", date(2026, 10, 9), base + timedelta(minutes=5), "40", "42")
        _mark(connection, "SHFE.AG2612", date(2026, 10, 10), base + timedelta(minutes=6), "100", "102")
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        port = OperatorPort()
        at_boundary = port.market_history(
            connection,
            instrument="SHFE.AG2612",
            as_of=(base + timedelta(minutes=5)).isoformat(),
            lookback_minutes=5,
        )["result"]
        assert at_boundary["trading_date"] == "2026-10-09"
        assert at_boundary["sample_count"] == 3  # start excluded; delayed consumption excluded
        assert at_boundary["coverage"]["five_minute_buckets"] == 2  # cutoff sample starts a partial bucket
        assert at_boundary["coverage"]["empty_buckets"] == 0
        assert [bucket["midpoint_close"] for bucket in at_boundary["five_minute_midpoint_proxy"]] == ["25", "41"]
        assert at_boundary["five_minute_midpoint_proxy"][-1]["partial_window"] is True
        before_boundary = port.market_history(
            connection,
            instrument="SHFE.AG2612",
            as_of=(base + timedelta(minutes=5)).isoformat(),
            lookback_minutes=5,
            trading_date="2026-10-10",
        )["result"]
        assert before_boundary["sample_count"] == 0
        assert before_boundary["coverage"]["five_minute_buckets"] == 1
        next_day = port.market_history(
            connection,
            instrument="SHFE.AG2612",
            as_of=(base + timedelta(minutes=7)).isoformat(),
            lookback_minutes=5,
        )["result"]
        assert next_day["trading_date"] == "2026-10-10"
        assert next_day["sample_count"] == 1


def test_cli_history_error_uses_versioned_envelope(db, capsys, monkeypatch):
    assert DATABASE_URL
    monkeypatch.setenv("FAO_DATABASE_URL", DATABASE_URL)
    assert (
        main(
            [
                "operator",
                "market",
                "history",
                "--instrument",
                "SHFE.AG2612",
                "--as-of",
                "2026-10-08T13:15:00",  # missing timezone
            ]
        )
        == 1
    )
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["protocol_version"] == "grok-operator-v1"
    assert envelope["error_code"] == "INVALID_AS_OF"
    assert main(["operator", "market", "history", "--instrument", "SHFE.AG2612", "--lookback-minutes", "abc"]) == 2
    assert json.loads(capsys.readouterr().out)["error_code"] == "INVALID_ARGUMENTS"
    assert main(["operator", "market", "history", "--instrument", "SHFE.AG2612", "--lookback-minutes", "361"]) == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "INVALID_HISTORY_WINDOW"
    assert main(["operator", "market", "history", "--instrument", "SHFE.AG2612", "--max-records", "0"]) == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "INVALID_HISTORY_LIMIT"
