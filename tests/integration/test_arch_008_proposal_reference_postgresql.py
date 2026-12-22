"""Actual PostgreSQL persistence/MVCC/reader integration in a disposable DB."""

from datetime import UTC, datetime, timedelta
import importlib.util
import os
from pathlib import Path
from unittest.mock import patch

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_shadow import CalendarEvent, SourceQuoteReader
from futures_agent_os.reference_market_data.proposal_reference import publish_reference, read_reference
import json


def source(instrument="DCE.LH2701"):
    rows = json.loads(Path("evidence/arch-008/2026-11-17/reference-cost-inputs/sources/records.json").read_text())
    return next(row for row in rows if row["instrument"] == instrument)


def quote(bid="10000", ask="10005", **extra):
    return {"bid_price": bid, "ask_price": ask, "as_of": "2026-11-17T06:30:00+00:00", **extra}


URL = os.environ.get("FAO_REFERENCE_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("fao_arch008_reference_" not in URL, reason="explicit disposable reference DB required")


@pytest.fixture
def db():
    assert "fao_arch008_reference_" in URL
    engine = create_engine(URL)
    spec = importlib.util.spec_from_file_location(
        "reference_migration", Path("migrations/versions/0037_arch_008_contract_reference.py")
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as c:
        c.execute(text("CREATE SCHEMA fao AUTHORIZATION fao_business_owner"))
        c.execute(text("GRANT USAGE ON SCHEMA fao TO fao_runtime,fao_agent_worker"))
        with patch.object(migration, "op", Operations(MigrationContext.configure(c))):
            migration.upgrade()
        # Quote reader uses these existing production tables; minimal empty
        # versions isolate the final RAM projection from stale SQL market marks.
        c.execute(
            text("""CREATE TABLE fao.grok_simulation_market_mark (
            snapshot_id UUID, instrument TEXT, trading_date DATE, as_of TIMESTAMPTZ,
            bid_price NUMERIC,ask_price NUMERIC,consume_seq BIGINT)""")
        )
        c.execute(
            text("""CREATE TABLE fao.grok_simulation_market_event (
            snapshot_id UUID,snapshot_sha256 TEXT,observation_sha256 TEXT,source_ref TEXT,
            event_time TIMESTAMPTZ,available_time TIMESTAMPTZ,processed_at TIMESTAMPTZ,status TEXT)""")
        )
    yield engine
    with engine.begin() as c:
        c.execute(text("DROP TABLE fao.grok_simulation_market_mark,fao.grok_simulation_market_event"))
        with patch.object(migration, "op", Operations(MigrationContext.configure(c))):
            migration.downgrade()
            migration.upgrade()
            migration.downgrade()
        c.execute(text("DROP SCHEMA fao"))
    engine.dispose()


def read(c, instrument="DCE.LH2701", at=None):
    return read_reference(
        c, instrument=instrument, decision_scope="main-lh-i-simulation", as_of=at or datetime.now(UTC)
    )


def old_source(instrument="DCE.LH2701"):
    value = source(instrument)
    value["acquired_at"] = "2020-01-01T00:00:00+00:00"
    return value


def test_persistence_idempotency_old_reference_reused_and_actual_reader_role(db):
    payload = old_source()
    with db.begin() as c:
        ref = publish_reference(c, payload)
    with db.begin() as c:
        before = c.execute(text("SELECT recorded_at FROM fao.contract_reference_parameter")).scalar_one()
        assert publish_reference(c, payload) == ref
        assert c.execute(text("SELECT recorded_at FROM fao.contract_reference_parameter")).scalar_one() == before
        assert c.execute(text("SELECT count(*) FROM fao.contract_reference_parameter")).scalar_one() == 1
    for role in ("fao_runtime", "fao_agent_worker"):
        with db.connect() as c:
            c.execute(text(f"SET ROLE {role}"))
            result = read(c)
            assert result["reference_sha256"] == ref
            assert result["acquired_at"] == "2020-01-01T00:00:00+00:00"
            assert result["published_at"] is None
            assert result["source_updated_text"] == "2026-11-13 20:33:24"
            assert DecimalString(result["age_seconds_since_acquisition"]) > 365 * 86400
            assert result["status"] == "AVAILABLE_REFERENCE"
            assert result["execution_authority"] is False
            c.execute(text("RESET ROLE"))


def DecimalString(value):
    from decimal import Decimal

    return Decimal(value)


def test_future_missing_exact_contract_and_rollback_not_visible(db):
    with db.begin() as c:
        assert read(c)["status"] == "MISSING"
        publish_reference(c, old_source())
        future = source("DCE.I2701")
        future["acquired_at"] = "2099-01-01T00:00:00+00:00"
        publish_reference(c, future)
    with db.connect() as c:
        assert read(c, "DCE.I2701")["status"] == "MISSING"
        assert read(c, at=datetime(2019, 1, 1, tzinfo=UTC))["status"] == "MISSING"
        with pytest.raises(ValueError, match="EXACT_SCOPE"):
            read(c, "DCE.LH2703")
    with db.connect() as c:
        changed = old_source()
        changed["parameters"]["tick_size"] = "10"
        publish_reference(c, changed)
        c.rollback()
    with db.connect() as c:
        assert read(c)["parameters"]["tick_size"] == "5"


def test_mvcc_excludes_later_commit_and_preserves_old_version(db):
    with db.begin() as c:
        publish_reference(c, old_source())
    reader = db.connect()
    try:
        reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        before = read(reader)
        changed = old_source()
        changed["acquired_at"] = "2021-01-01T00:00:00+00:00"
        changed["parameters"]["fees"]["open"]["value"] = "0.0003"
        with db.begin() as c:
            publish_reference(c, changed)
        assert read(reader, at=datetime.now(UTC))["reference_sha256"] == before["reference_sha256"]
        with db.connect() as c:
            assert read(c)["parameters"]["fees"]["open"]["value"] == "0.0003"
            assert c.execute(text("SELECT count(*) FROM fao.contract_reference_parameter")).scalar_one() == 2
    finally:
        reader.close()


def test_final_ram_projection_costs_when_sql_quote_records_empty(db):
    with db.begin() as c:
        publish_reference(c, old_source())
    now = datetime.now(UTC)
    event = CalendarEvent(
        "test-account",
        "main-lh-i-simulation",
        "DCE.LH2701",
        now.date().isoformat(),
        "a" * 64,
        1,
        "DAY",
        now - timedelta(minutes=1),
        now + timedelta(minutes=1),
        now,
        "test:calendar",
    )
    ram_quote = quote("10100", "10105", as_of=now.isoformat(), instrument=event.instrument)

    def project(c, event, cutoff):
        return {
            "proposal_reference_parameters": read_reference(
                c, instrument=event.instrument, decision_scope=event.decision_scope, as_of=cutoff
            )
        }

    reader = SourceQuoteReader(
        db, research_projection=project, market_projection=lambda c, e, t: {"quote_records": [ram_quote]}
    )
    snapshot = reader.read(event, now)
    estimate = snapshot["proposal_reference_inputs"]["vendor_baseline"]
    assert estimate["quote_basis"] == ram_quote
    assert estimate["one_lot_scenarios"]["LONG"]["entry_price"] == "10105"
    assert snapshot["source_read_snapshot"]["isolation"] == "REPEATABLE_READ_READ_ONLY"
    assert snapshot["execution_authority"] is False
