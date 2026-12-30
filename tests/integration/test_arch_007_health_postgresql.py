"""Installed health from actual owner facts, never an operator true flag."""

from datetime import datetime, timedelta
from dataclasses import replace
import pytest
from sqlalchemy import text
from futures_agent_os.adapters.internal_health import refresh_internal_health
from futures_agent_os.adapters.arch_plan_runtime import BoundPlanRuntime
from futures_agent_os.decision.producer_fence import lock_account
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move, claim  # noqa:F401


@pytest.fixture
def setup(request):
    return request.getfixturevalue("producer_setup")


def seed(db):
    with db.begin() as c:
        c.execute(text("DELETE FROM fao.grok_simulation_outage"))
        c.execute(
            text("""INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,updated_at)
        VALUES(true,'RUNNING',clock_timestamp(),clock_timestamp(),clock_timestamp())
        ON CONFLICT(singleton) DO UPDATE SET status='RUNNING',heartbeat_at=clock_timestamp(),updated_at=clock_timestamp()""")
        )
        c.execute(text("UPDATE fao.autonomy_health_permit SET permits=false"))


def test_health_refresh_real_owner_admission_short_ttl(setup):
    db, runtime, intent, current, _ = setup
    move(db, intent)
    seed(db)

    def facts(c, t):
        return refresh_internal_health(c, runtime.read_facts(c, t), strategy_ref="strategy:test")

    bound = BoundPlanRuntime(
        db, account_id=intent.plan.account_id.value, decision_scope="test", config_version="v1", read_facts=facts
    )
    result = bound.submit("healthy-installed", intent, now=current[0].market.as_of, producer_claim=claim(db, intent))
    assert result["outcome"] == "RESOLVED", result
    with db.connect() as c:
        health = (
            c.execute(
                text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
            .mappings()
            .one()
        )
        assert health["permits"] and timedelta(0) < health["valid_until_at"] - health["recorded_at"] <= timedelta(
            seconds=5
        )
        assert datetime.fromisoformat(result["resolved"]["expires_at"]) <= health["valid_until_at"]


@pytest.mark.parametrize(
    "failure",
    [
        "stale_service",
        "offline",
        "future_service",
        "outage",
        "paused",
        "unconsumed",
        "expired_mandate",
        "expired_mode",
        "stale_quote",
    ],
)
def test_health_fail_closed_revokes_previous_true(setup, failure):
    db, runtime, intent, current, _ = setup
    move(db, intent)
    seed(db)
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        healthy = refresh_internal_health(
            c, runtime.read_facts(c, current[0].market.as_of), strategy_ref="strategy:test"
        )
        assert healthy.health_permits
        values = healthy
        if failure == "stale_service":
            c.execute(
                text("UPDATE fao.grok_simulation_service SET heartbeat_at=clock_timestamp()-interval '11 seconds'")
            )
        if failure == "offline":
            c.execute(text("UPDATE fao.grok_simulation_service SET status='STOPPED'"))
        if failure == "future_service":
            c.execute(text("UPDATE fao.grok_simulation_service SET heartbeat_at=clock_timestamp()+interval '1 second'"))
        if failure == "outage":
            c.execute(
                text(
                    "INSERT INTO fao.grok_simulation_outage(started_at,reason) VALUES(clock_timestamp(),'CAPTURE_UNAVAILABLE')"
                )
            )
        if failure == "paused":
            c.execute(text("UPDATE fao.grok_operator_control SET paused=true"))
        if failure == "unconsumed":
            c.execute(text("UPDATE fao.grok_simulation_market_event SET status='SKIPPED_STALE'"))
        if failure == "expired_mandate":
            values = replace(
                values,
                mandate=replace(
                    values.mandate,
                    expires_at=type(values.mandate.expires_at).from_datetime(
                        values.mandate.recorded_at.value + timedelta(microseconds=1)
                    ),
                ),
            )
        if failure == "expired_mode":
            values = replace(
                values,
                binding=replace(
                    values.binding,
                    expires_at=type(values.binding.expires_at).from_datetime(
                        values.binding.recorded_at.value + timedelta(microseconds=1)
                    ),
                ),
            )
        if failure == "stale_quote":
            from arch004_market_fixture import _market, at

            values = replace(values, market=_market(at(-28), at(-27), same_rule_as=values.market))
            c.execute(
                text("""INSERT INTO fao.grok_simulation_market_event
            SELECT :id,:sha,:observation,:obsha,instrument,event_time,available_time,processed_at,source_ref,'CONSUMED',reason
            FROM fao.grok_simulation_market_event WHERE snapshot_id=:original"""),
                {
                    "id": values.market.snapshot_id.value,
                    "sha": values.market.expected_content_sha256,
                    "observation": values.market.active_observations[-1].observation_id.value,
                    "obsha": "b" * 64,
                    "original": healthy.market.snapshot_id.value,
                },
            )
        result = refresh_internal_health(c, values, strategy_ref="strategy:test")
        assert not result.health_permits
        assert not c.execute(
            text("SELECT permits FROM fao.autonomy_health_permit WHERE account_id=:id"),
            {"id": intent.plan.account_id.value},
        ).scalar_one()


def test_health_publisher_rollback_does_not_publish_true(setup):
    db, runtime, intent, current, _ = setup
    move(db, intent)
    seed(db)
    with db.connect() as c:
        transaction = c.begin()
        lock_account(c, intent.plan.account_id.value)
        result = refresh_internal_health(
            c, runtime.read_facts(c, current[0].market.as_of), strategy_ref="strategy:test"
        )
        assert result.health_permits
        transaction.rollback()
    with db.connect() as c:
        assert not c.execute(
            text("SELECT permits FROM fao.autonomy_health_permit WHERE account_id=:id"),
            {"id": intent.plan.account_id.value},
        ).scalar_one()


def test_health_false_does_not_block_existing_position_protection(setup):
    from arch004_market_fixture import _market, at

    db, runtime, intent, current, _ = setup
    move(db, intent)
    accepted = runtime.submit(
        "before-health-loss", intent, now=current[0].market.as_of, producer_claim=claim(db, intent)
    )
    assert accepted["outcome"] == "RESOLVED"
    seed(db)
    quote = _market(at(15), at(16), same_rule_as=current[0].market)
    assert runtime.market_event(quote, now=quote.as_of)
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        c.execute(text("UPDATE fao.grok_simulation_service SET status='STOPPED'"))
        assert not refresh_internal_health(c, current[0], strategy_ref="strategy:test").health_permits
    stop = _market(at(17), at(18), bid="5980", ask="5981", same_rule_as=current[0].market)
    assert runtime.market_event(stop, now=stop.as_of)
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
