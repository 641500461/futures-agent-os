"""Independent installed health probes, actual owner with isolated synthetic Q4."""

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_arch_007_producer_postgresql import setup as _setup, move, claim  # noqa: E402
from test_arch_004_plan_owner_postgresql import setup as owner_setup, simulation_db  # noqa: E402,F401
from test_arch_007_health_postgresql import seed  # noqa: E402
from arch004_market_fixture import _market  # noqa: E402
from futures_agent_os.adapters.internal_health import refresh_internal_health  # noqa: E402
from futures_agent_os.adapters.arch_plan_runtime import BoundPlanRuntime  # noqa: E402
from futures_agent_os.decision.producer_fence import lock_account  # noqa: E402
from futures_agent_os.shared_kernel import RecordedAt  # noqa: E402
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation  # noqa: E402


@pytest.fixture(name="producer")
def producer_fixture(request):
    yield from _setup.__wrapped__(request)


def bound_owner(db, runtime, intent):
    def facts(c, now):
        return refresh_internal_health(c, runtime.read_facts(c, now), strategy_ref="strategy:test")

    return BoundPlanRuntime(
        db, account_id=intent.plan.account_id.value, decision_scope="test", config_version="v1", read_facts=facts
    )


def test_old_caller_clock_cannot_backdate_installed_admission(producer):
    db, runtime, intent, current, _ = producer
    move(db, intent)
    seed(db)
    old = RecordedAt.from_datetime(current[0].market.as_of.value - timedelta(days=1))
    result = bound_owner(db, runtime, intent).submit(
        "independent-health-old-caller", intent, now=old, producer_claim=claim(db, intent)
    )
    assert result["outcome"] == "RESOLVED", result
    with db.connect() as c:
        permit = c.execute(
            text("SELECT recorded_at,valid_until_at FROM fao.autonomy_health_permit WHERE account_id=:id"),
            {"id": intent.plan.account_id.value},
        ).one()
        assert permit.recorded_at > old.value + timedelta(hours=23)
        assert result["resolved"]["expires_at"] <= permit.valid_until_at.isoformat()


def test_heartbeat_remainder_caps_health_not_five_seconds_from_now(producer):
    db, runtime, intent, current, _ = producer
    move(db, intent)
    seed(db)
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        c.execute(text("UPDATE fao.grok_simulation_service SET heartbeat_at=clock_timestamp()-interval '9 seconds'"))
        result = refresh_internal_health(
            c, runtime.read_facts(c, current[0].market.as_of), strategy_ref="strategy:test"
        )
        assert result.health_permits
        heartbeat = c.execute(text("SELECT heartbeat_at FROM fao.grok_simulation_service")).scalar_one()
        assert result.health_valid_until.value == heartbeat + timedelta(seconds=10)
        assert timedelta(0) < result.health_valid_until.value - result.owner_checked_at.value <= timedelta(seconds=1)


@pytest.mark.parametrize("mutation", ["missing_permit", "wrong_consumed_hash"])
def test_missing_owner_record_or_mismatched_consumed_hash_does_not_mint_permit(producer, mutation):
    db, runtime, intent, current, _ = producer
    move(db, intent)
    seed(db)
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        if mutation == "missing_permit":
            c.execute(text("DELETE FROM fao.autonomy_health_permit"))
        else:
            c.execute(text("UPDATE fao.grok_simulation_market_event SET snapshot_sha256=repeat('c',64)"))
        result = refresh_internal_health(
            c, runtime.read_facts(c, current[0].market.as_of), strategy_ref="strategy:test"
        )
        assert not result.health_permits and result.health_valid_until is None
        if mutation == "missing_permit":
            assert c.execute(text("SELECT count(*) FROM fao.autonomy_health_permit")).scalar_one() == 0


def test_generation_rollback_revokes_true_even_if_control_unpaused_and_hardstop_survives(producer):
    db, runtime, intent, current, sim = producer
    move(db, intent)
    seed(db)
    result = bound_owner(db, runtime, intent).submit(
        "independent-health-before-rollback", intent, now=current[0].market.as_of, producer_claim=claim(db, intent)
    )
    assert result["outcome"] == "RESOLVED", result
    owner_time = datetime.fromisoformat(result["execution_facts"]["observed_at"])
    opening_time = RecordedAt.from_datetime(owner_time + timedelta(milliseconds=100))
    opening = _market(opening_time, opening_time, same_rule_as=current[0].market)
    assert len(runtime.market_event(opening, now=opening.as_of)) == 1
    move(db, intent, 1, "rollback", "PAUSED_NEW_OPEN")
    with db.begin() as c:
        lock_account(c, intent.plan.account_id.value)
        c.execute(text("UPDATE fao.grok_operator_control SET paused=false"))
        facts = refresh_internal_health(c, runtime.read_facts(c, current[0].market.as_of), strategy_ref="strategy:test")
        assert not facts.health_permits
        assert not c.execute(
            text("SELECT permits FROM fao.autonomy_health_permit WHERE account_id=:id"),
            {"id": intent.plan.account_id.value},
        ).scalar_one()
        c.execute(text("UPDATE fao.grok_simulation_service SET status='STOPPED'"))
    stop_time = RecordedAt.from_datetime(owner_time + timedelta(milliseconds=200))
    stop = _market(stop_time, stop_time, bid="5988", ask="5990", same_rule_as=opening)
    with db.begin() as c:
        assert len(PersistentSimulation().consume_snapshot(c, stop, stop.as_of)) == 1
        assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0
