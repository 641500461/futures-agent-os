"""Cross-midnight test-only comparison. Executed only by check_postgres.py on its own cluster."""

from dataclasses import replace
from datetime import date, timedelta
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_shadow import SourceQuoteReader, due_calendar_events
from test_arch_007_scheduler_events_postgresql import (  # noqa: F401
    build,
    owner_setup,
    producer_setup,
    setup,
    simulation_db,
)


@pytest.fixture(autouse=True)
def check_cluster():
    url = os.environ["FAO_DATABASE_URL"]
    assert "fao_arch007_shadow_fao_arch004_shadow_clockpair" in url
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as c:
            database, path, listen, port = c.execute(
                text(
                    "SELECT current_database(),current_setting('data_directory'),current_setting('listen_addresses'),current_setting('port')"
                )
            ).one()
            assert database == "fao_arch007_shadow_fao_arch004_shadow_clockpair" and listen == ""
            assert Path(path).samefile(os.environ["TEMPORARY_CLUSTER_DIRECTORY"])
            assert port == os.environ["PGPORT"]
    finally:
        engine.dispose()


def test_two_trading_dates_only_one_matches_one_actual_snapshot(request, tmp_path):
    fixture = request.getfixturevalue("setup")
    engine, _, intent, current, _ = fixture
    s, transport, now = build(fixture, tmp_path)
    source = current[0].market
    event = due_calendar_events(
        s.calendar_path,
        s.calendar_sha256,
        account_id=str(intent.plan.account_id),
        decision_scope="test",
        instrument=intent.plan.instrument,
        now=now,
    )[0]
    with engine.connect() as c:
        day = c.scalar(
            text("SELECT trading_date::text FROM fao.grok_simulation_market_mark WHERE snapshot_id=:source"),
            dict(source=source.snapshot_id.value),
        )
    assert day == source.trading_date_resolution.trading_date.value.isoformat()
    wrong = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    reader = SourceQuoteReader(engine)
    confirmed = reader.read(replace(event, trading_date=day), now)
    mismatched = reader.read(replace(event, trading_date=wrong), now)
    prior = reader.read(replace(event, trading_date=now.date().isoformat()), now)
    assert len(confirmed["quote_records"]) == 1
    assert confirmed["quote_records"][0]["snapshot_id"] == str(source.snapshot_id)
    assert not mismatched["quote_records"]
    assert prior["quote_records"] == (confirmed if now.date().isoformat() == day else mismatched)["quote_records"]
    assert event.trading_date == day, "Synthetic scheduler calendar must match its owner mark."
    assert not transport.calls
    assert confirmed["execution_authority"] is mismatched["execution_authority"] is False
