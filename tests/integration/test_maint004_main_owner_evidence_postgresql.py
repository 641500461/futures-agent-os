"""Main selected source evidence shares the actual owner fill transaction."""

import pytest
from sqlalchemy import text

from test_arch_004_plan_owner_postgresql import setup, simulation_db, _market, at  # noqa: F401


def test_main_fill_source_write_failure_rolls_back_actual_owner_effects(setup):  # noqa: F811
    db, runtime, intent, current, sim = setup
    with db.begin() as connection:
        connection.execute(text("CREATE TABLE IF NOT EXISTS fao.maint004_test_sources(id TEXT PRIMARY KEY)"))
        connection.execute(text("TRUNCATE fao.maint004_test_sources"))
    accepted = runtime.submit("maint004-source-atomic", intent, now=current[0].market.as_of)
    assert accepted["outcome"] == "RESOLVED"
    later = _market(at(15), at(16), same_rule_as=current[0].market)
    seen = []

    def fail(connection, market, now, changes):
        assert changes["fills"]
        seen.append(market.snapshot_id)
        raise OSError("injected selected source storage failure")

    with pytest.raises(OSError, match="selected source"):
        runtime.market_event(later, now=later.as_of, record_evidence=fail)
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0

    def record(connection, market, now, changes):
        connection.execute(text("CREATE TABLE IF NOT EXISTS fao.maint004_test_sources(id TEXT PRIMARY KEY)"))
        connection.execute(text("INSERT INTO fao.maint004_test_sources VALUES(:id)"), {"id": str(market.snapshot_id)})

    assert len(runtime.market_event(later, now=later.as_of, record_evidence=record)) == 1
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.maint004_test_sources")).scalar_one() == 1


def test_main_evidence_recorder_persists_actual_snapshot_and_rolls_back_with_owner(setup):  # noqa: F811
    from futures_agent_os.adapters.main_market_evidence import MainMarketEvidence

    db, runtime, intent, current, sim = setup
    with db.begin() as connection:
        MainMarketEvidence.initialize(connection)
    assert runtime.submit("maint004-real-recorder", intent, now=current[0].market.as_of)["outcome"] == "RESOLVED"
    later = _market(at(15), at(16), same_rule_as=current[0].market)
    recorder = MainMarketEvidence({})

    def fail_after_record(connection, market, now, changes):
        recorder(connection, market, now, changes)
        raise OSError("after actual Main evidence insert")

    with pytest.raises(OSError, match="actual Main evidence"):
        runtime.market_event(later, now=later.as_of, record_evidence=fail_after_record)
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.maint004_market_evidence")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
    assert len(runtime.market_event(later, now=later.as_of, record_evidence=recorder)) == 1
    with db.connect() as connection:
        payload = connection.execute(text("SELECT payload FROM fao.maint004_market_evidence")).scalar_one()
        assert payload["mode"] == "MAIN_MANAGED_LOCAL_SIMULATION"
        assert len(payload["changes"]["fills"]) == 1
        assert payload["snapshot"]["snapshot_id"] == str(later.snapshot_id)
