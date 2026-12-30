"""Real commit/MVCC tests; only explicitly named disposable research-bar DBs."""

import importlib.util
import os
from pathlib import Path
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text
from alembic.migration import MigrationContext
from alembic.operations import Operations

from test_arch_008_research_bars import NOW, stored, inputs
from futures_agent_os.adapters.tqsdk_research_bars import publish_research_bars, read_research_bars

URL = os.environ.get("FAO_BAR_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif("fao_arch008_bars_" not in URL, reason="explicit disposable bar database required")


@pytest.fixture
def db():
    assert "fao_arch008_bars_" in URL
    engine = create_engine(URL)
    spec = importlib.util.spec_from_file_location(
        "bar_migration", Path("migrations/versions/0034_arch_008_research_bars.py")
    )
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as c:
        c.execute(text("CREATE SCHEMA IF NOT EXISTS fao AUTHORIZATION fao_business_owner"))
        with patch.object(migration, "op", Operations(MigrationContext.configure(c))):
            migration.upgrade()
    yield engine
    with engine.begin() as c:
        with patch.object(migration, "op", Operations(MigrationContext.configure(c))):
            migration.downgrade()
        c.execute(text("DROP SCHEMA fao"))
    engine.dispose()


def project(connection, root, cutoff):
    return read_research_bars(connection, root, instrument="SHFE.AG2612", as_of=cutoff, min_bars=2, max_bars=20)


def begin_rr(db):
    connection = db.connect()
    connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    cutoff = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    connection.execute(text("SELECT count(*) FROM fao.research_bar_publication")).scalar_one()
    return connection, cutoff


def test_files_created_before_cutoff_but_committed_after_snapshot_are_excluded(db, tmp_path):
    manifest = stored(tmp_path)
    with db.begin() as writer:
        publish_research_bars(writer, tmp_path, manifest)
        reader, cutoff = begin_rr(db)  # metadata timestamp predates cutoff, but writer has not committed
        assert project(reader, tmp_path, cutoff)["research_bars"] == []
    try:
        assert project(reader, tmp_path, datetime.now(UTC))["research_bars"] == []  # same MVCC snapshot
    finally:
        reader.close()
    fresh, after = begin_rr(db)
    try:
        result = project(fresh, tmp_path, after)
        assert result["research_bar_status"] == "READY" and len(result["research_bars"]) == 3
        assert result["research_bars"][0]["available_at"] == NOW.isoformat()
    finally:
        fresh.close()


def test_retry_idempotent_and_corrections_have_lineage_without_overwriting_old_facts(db, tmp_path):
    manifest = stored(tmp_path)
    with db.begin() as c:
        publish_research_bars(c, tmp_path, manifest)
    with db.begin() as c:
        before = c.execute(text("SELECT published_at FROM fao.research_bar_publication")).scalar_one()
        publish_research_bars(c, tmp_path, manifest)
        assert c.execute(text("SELECT published_at FROM fao.research_bar_publication")).scalar_one() == before
        assert c.execute(text("SELECT count(*) FROM fao.research_bar_publication")).scalar_one() == 1
    rows, *_ = inputs()
    rows[0]["volume"] = 20
    later = stored(tmp_path, rows, acquired=NOW + timedelta(seconds=1))
    with db.begin() as c:
        publish_research_bars(c, tmp_path, later)
    reader, cutoff = begin_rr(db)
    try:
        result = project(reader, tmp_path, cutoff)
        assert result["research_bars"][0]["volume"] == "20"
        assert len(result["research_bar_coverage"]["corrections"]) == 1
        assert len(result["research_bar_source_refs"]) == 2
    finally:
        reader.close()


def test_publication_cutoff_and_source_scope_and_required_rr_fail_closed(db, tmp_path):
    manifest = stored(tmp_path)
    with db.begin() as c:
        publish_research_bars(c, tmp_path, manifest)
    reader, cutoff = begin_rr(db)
    try:
        assert project(reader, tmp_path, NOW)["research_bar_status"] == "NEED_MORE_DATA"
        assert read_research_bars(reader, tmp_path, instrument="SHFE.AU2612", as_of=cutoff)["research_bars"] == []
    finally:
        reader.close()
    with db.connect() as c:
        with pytest.raises(ValueError, match="RR_READ_ONLY"):
            project(c, tmp_path, datetime.now(UTC))


def test_missing_or_corrupt_immutable_files_never_publish(db, tmp_path):
    manifest = stored(tmp_path)
    path = tmp_path / "objects" / manifest.content_hash.removeprefix("sha256:")
    path.chmod(0o600)
    path.write_bytes(b"{}")
    with db.begin() as c:
        with pytest.raises(ValueError):
            publish_research_bars(c, tmp_path, manifest)
        assert c.execute(text("SELECT count(*) FROM fao.research_bar_publication")).scalar_one() == 0


def test_conflicting_same_acquisition_is_not_silently_a_new_revision(db, tmp_path):
    first = stored(tmp_path)
    rows, *_ = inputs()
    rows[0]["volume"] = 23
    conflict = stored(tmp_path, rows)
    with db.begin() as c:
        publish_research_bars(c, tmp_path, first)
        publish_research_bars(c, tmp_path, conflict)
    reader, cutoff = begin_rr(db)
    try:
        with pytest.raises(ValueError, match="REVISION_CONFLICT"):
            project(reader, tmp_path, cutoff)
    finally:
        reader.close()


def test_research_grant_never_becomes_current_simulation_decision_right(db, tmp_path):
    from futures_agent_os.adapters.tqsdk_research_bars import store_research_bars
    from test_arch_008_research_bars import grant

    first = stored(tmp_path)
    with db.begin() as c:
        publish_research_bars(c, tmp_path, first)
    reader, cutoff = begin_rr(db)
    try:
        result = project(reader, tmp_path, cutoff)
        assert result["research_bar_status"] == "READY"
        assert result["research_bar_decision_eligible"] is False
        assert result["research_bar_permitted_uses"] == ["LOCAL_RAW_RETENTION", "RESEARCH"]
    finally:
        reader.close()
    rows, instrument, tick, calendar = inputs()
    authorized = {**grant(), "allowed_uses": ["RESEARCH", "LOCAL_RAW_RETENTION", "SIMULATION_DECISION"]}
    second = store_research_bars(
        rows,
        instrument=instrument,
        tick=tick,
        calendar=calendar,
        reference_ref="fixture:tick",
        grant=authorized,
        root=tmp_path,
        acquired_at=NOW + timedelta(seconds=1),
        ingested_at=NOW + timedelta(seconds=1),
    )
    with db.begin() as c:
        publish_research_bars(c, tmp_path, second)
    reader, cutoff = begin_rr(db)
    try:
        # Conservative intersection over selected publication inputs keeps older research-only use restricted.
        assert project(reader, tmp_path, cutoff)["research_bar_decision_eligible"] is False
    finally:
        reader.close()
    # A separate exact source store/catalog containing only explicitly eligible inputs preserves that use.
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.research_bar_publication WHERE dataset_id=:id"), {"id": first.dataset_id.value})
    reader, cutoff = begin_rr(db)
    try:
        assert project(reader, tmp_path, cutoff)["research_bar_decision_eligible"] is True
    finally:
        reader.close()


def test_native_daily_publication_projects_actual_closes_at_requested_cadence(db, tmp_path):
    from test_arch_008_daily_bars import daily_inputs, ACQUIRED
    from test_arch_008_research_bars import grant
    from futures_agent_os.adapters.tqsdk_research_bars import store_research_bars

    rows, instrument, tick, calendar = daily_inputs()
    manifest = store_research_bars(
        rows,
        instrument=instrument,
        tick=tick,
        calendar=calendar,
        grant=grant(),
        root=tmp_path,
        reference_ref="fixture:daily-tick",
        acquired_at=ACQUIRED,
        ingested_at=ACQUIRED,
        duration_seconds=86400,
    )
    with db.begin() as c:
        publish_research_bars(c, tmp_path, manifest)
    reader, cutoff = begin_rr(db)
    try:
        result = read_research_bars(
            reader, tmp_path, instrument="SHFE.AG2612", as_of=cutoff, duration_seconds=86400, min_bars=2, max_bars=40
        )
        assert result["research_bar_status"] == "READY" and len(result["research_bars"]) == 2
        assert result["research_bars"][-1]["end"] == "2026-08-26T07:00:00+00:00"
        assert result["research_bar_coverage"]["duration_seconds"] == 86400
        assert result["research_bar_decision_eligible"] is False  # research rights are not silently promoted
    finally:
        reader.close()


@pytest.mark.parametrize("daily_permitted", [False, True])
def test_two_native_publications_to_five_closed_frames_at_one_cutoff(db, tmp_path, daily_permitted):
    """Use realistic file, grant, DB visibility and phase checks all the way to the proposal."""
    from decimal import Decimal
    from types import SimpleNamespace
    from test_arch_008_daily_bars import daily_inputs
    from test_arch_008_research_bars import grant
    from test_multiframe_candidate import ECON, PULLBACK, history
    from futures_agent_os.adapters.tqsdk_research_bars import store_research_bars
    from futures_agent_os.agent_orchestration import bar_inputs
    from futures_agent_os.agent_orchestration.bar_candidate import propose
    from futures_agent_os.agent_orchestration.research_proposals import InstalledResearchProjection

    days, instrument, tick, calendar = daily_inputs([i for i in range(17) if i % 7 not in (4, 5)])
    start = datetime(2026, 9, 10, 1, tzinfo=UTC)
    cutoff = start + timedelta(minutes=30, seconds=3)
    event = SimpleNamespace(
        instrument=instrument.reference_id, phase_start=start, phase_end=start + timedelta(minutes=75)
    )
    finished, _ = history()
    # Both forming bars are deliberately extreme. Neither can enter a proposal.
    minutes = [
        dict(
            **{k: int(v) for k, v in candle._asdict().items()},
            open_oi=100,
            close_oi=101,
            id=400 + i,
            datetime=int((start + timedelta(minutes=i)).timestamp()) * 10**9,
        )
        for i, candle in enumerate(finished + finished[-1:])
    ]
    for data in (minutes, days):
        data[-1].update(high=999, close=999)
    with db.begin() as c:
        for duration, rows, acquired in [(86400, days, start), (60, minutes, cutoff - timedelta(seconds=2))]:
            rights = grant()
            if duration == 60 or daily_permitted:
                rights["allowed_uses"].append("SIMULATION_DECISION")
            manifest = store_research_bars(
                rows,
                instrument=instrument,
                tick=tick,
                calendar=calendar,
                grant=rights,
                root=tmp_path,
                reference_ref="fixture:daily-tick",
                acquired_at=acquired,
                ingested_at=acquired,
                duration_seconds=duration,
            )
            publish_research_bars(c, tmp_path, manifest)
        # Fixture-only clock in this disposable database. The minute publication
        # becomes visible later than acquisition and one second before observation.
        c.execute(text("UPDATE fao.research_bar_publication SET published_at=ingested_at + interval '1 second'"))
    projection = InstalledResearchProjection(
        account_id="fixture",
        strategy_ref="fixture",
        bar_config=bar_inputs.config(str(tmp_path)),
        proposals_enabled=False,
    )
    reader, _ = begin_rr(db)
    try:
        early = projection(reader, event, cutoff - timedelta(seconds=2))
        assert early["research_bar_status"] == "NEED_MORE_DATA"
        assert early["research_bar_series"]["86400"]["research_bar_status"] == "READY"
        payload = projection(reader, event, cutoff)
    finally:
        reader.close()
    payload.update(
        instrument=event.instrument,
        trading_date="2026-09-10",
        session="DAY",
        snapshot_at=cutoff.isoformat(),
        phase_start=start.isoformat(),
        phase_end=event.phase_end.isoformat(),
    )
    if not daily_permitted:
        with pytest.raises(ValueError, match="BAR_SOURCE_SCOPE_MISMATCH"):
            bar_inputs.inputs(payload, ECON.tick)
        return
    bars, prior = bar_inputs.inputs(payload, ECON.tick)
    assert bars == finished and prior.day.close == prior.week.close == 102
    assert prior.trading_days == 5 and prior.week_start.isoformat() == "2026-08-31"
    result = propose(PULLBACK, bars, prior, ECON, Decimal(500), cutoff, start, event.phase_end, "a" * 64)
    assert result["candidate"]["direction"] == "LONG" and not result["execution_authority"]


def expiring_publication(db, root, *, afternoon=False, expires=None):
    """Publish while the grant is effective, then test a later read cutoff."""
    from test_arch_008_research_bars import grant
    from futures_agent_os.adapters.tqsdk_research_bars import store_research_bars

    rows, instrument, tick, calendar = inputs()
    acquired = NOW + (timedelta(hours=4, minutes=30) if afternoon else timedelta())
    if afternoon:
        for row in rows:
            row["datetime"] += 16200 * 1_000_000_000
    rights = {**grant(), "allowed_uses": ["RESEARCH", "LOCAL_RAW_RETENTION", "SIMULATION_DECISION"]}
    if expires is not None:
        rights["effective_until"] = expires.isoformat()
    manifest = store_research_bars(
        rows,
        instrument=instrument,
        tick=tick,
        calendar=calendar,
        reference_ref="fixture:exact-ag-tick",
        grant=rights,
        root=root,
        acquired_at=acquired,
        ingested_at=acquired,
    )
    with db.begin() as c:
        publish_research_bars(c, root, manifest)
    return manifest


@pytest.mark.parametrize("phase_scoped", [True, False])
def test_expired_previous_phase_grant_is_excluded_only_for_exact_phase(db, tmp_path, phase_scoped):
    with db.connect() as c:
        expiry = c.execute(text("SELECT clock_timestamp() + interval '1 day'")).scalar_one()
    expiring_publication(db, tmp_path, expires=expiry)
    current = expiring_publication(db, tmp_path, afternoon=True)
    reader, _ = begin_rr(db)
    try:
        kwargs = (
            {"phase_start": NOW.replace(hour=5, minute=30), "phase_end": NOW.replace(hour=7, minute=0)}
            if phase_scoped
            else {}
        )

        def read():
            return read_research_bars(
                reader,
                tmp_path,
                instrument="SHFE.AG2612",
                as_of=expiry + timedelta(seconds=1),
                min_bars=2,
                max_bars=20,
                **kwargs,
            )

        if phase_scoped:
            result = read()
            assert result["research_bar_status"] == "READY"
            assert result["research_bar_decision_eligible"] is True
            assert len(result["research_bars"]) == 3
            assert result["research_bar_source_refs"] == ["research-bar:" + str(current.dataset_id)]
        else:
            with pytest.raises(ValueError, match="BAR_SOURCE_GRANT_NOT_EFFECTIVE"):
                read()
    finally:
        reader.close()


def test_expired_grant_acquired_in_requested_phase_still_rejected(db, tmp_path):
    with db.connect() as c:
        expiry = c.execute(text("SELECT clock_timestamp() + interval '1 day'")).scalar_one()
    expiring_publication(db, tmp_path, afternoon=True, expires=expiry)
    reader, _ = begin_rr(db)
    try:
        with pytest.raises(ValueError, match="BAR_SOURCE_GRANT_NOT_EFFECTIVE"):
            read_research_bars(
                reader,
                tmp_path,
                instrument="SHFE.AG2612",
                as_of=expiry + timedelta(seconds=1),
                min_bars=2,
                max_bars=20,
                phase_start=NOW.replace(hour=5, minute=30),
                phase_end=NOW.replace(hour=7, minute=0),
            )
    finally:
        reader.close()
