"""Research metadata never replaces canonical JIT health/order admission."""

import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/integration"))
sys.path.insert(0, str(ROOT / "tests/contract"))
from test_arch_007_owner_research_postgresql import read  # noqa: E402
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move, claim  # noqa: E402,F401
from test_arch_007_health_postgresql import seed  # noqa: E402
from futures_agent_os.adapters.arch_plan_runtime import BoundPlanRuntime, CanonicalExecutionFactsReader  # noqa: E402
from futures_agent_os.adapters.internal_health import refresh_internal_health  # noqa: E402
from futures_agent_os.learning_review.arch_learning import normalized  # noqa: E402


@pytest.mark.parametrize("condition", ["healthy", "offline", "missing_permit"])
def test_old_false_is_immutable_research_metadata_current_owner_still_decides(request, condition):
    value = request.getfixturevalue("producer_setup")
    db, _, intent, current, _ = value
    move(db, intent)
    seed(db)
    with db.begin() as c:
        if condition == "offline":
            c.execute(text("UPDATE fao.grok_simulation_service SET status='STOPPED'"))
        if condition == "missing_permit":
            c.execute(
                text("DELETE FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
        raw = (
            c.execute(
                text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
            .mappings()
            .one_or_none()
        )
        before = None if raw is None else dict(raw)
    projection, _, _ = read(value)
    assert "health" not in projection["risk_facts"]
    health = projection["risk_facts"]["last_admission_evaluation"]
    assert health["record_type"] == "LAST_ADMISSION_EVALUATION"
    assert health["current_intent_health"] == "NOT_EVALUATED"
    assert health["evaluation_mode"] == "JIT_ON_COMPLETE_INTENT"
    assert health["stored_health_permit"] == normalized(before)
    assert projection["risk_facts"]["execution_authority"] is False
    with db.connect() as c:
        raw = (
            c.execute(
                text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
            .mappings()
            .one_or_none()
        )
        assert (None if raw is None else dict(raw)) == before
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    facts = current[0]
    canonical = CanonicalExecutionFactsReader(
        market_reader=lambda c, now: current[0].market,
        mandate=facts.mandate,
        binding=facts.binding,
        constitution=facts.constitution,
        qualified_run_versions=frozenset({facts.binding.run_versions_hash}),
    )

    def jit(c, now):
        return refresh_internal_health(c, canonical(c, now), strategy_ref="strategy:test")

    owner = BoundPlanRuntime(
        db, account_id=intent.plan.account_id.value, decision_scope="test", config_version="v1", read_facts=jit
    )
    result = owner.submit(
        "independent-jit-semantics-" + condition, intent, now=facts.market.as_of, producer_claim=claim(db, intent)
    )
    with db.connect() as c:
        order_count = c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one()
        raw = (
            c.execute(
                text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
            .mappings()
            .one_or_none()
        )
        if condition == "healthy":
            assert result["outcome"] == "RESOLVED", result
            assert order_count == 1 and raw["permits"] is True
            assert raw["state_version"] == before["state_version"] + 1
            assert timedelta(0) < raw["valid_until_at"] - raw["recorded_at"] <= timedelta(seconds=5)
            assert result["resolved"]["expires_at"] <= raw["valid_until_at"].isoformat()
        else:
            assert result["outcome"] != "RESOLVED" and order_count == 0
            assert raw is None if condition == "missing_permit" else raw["permits"] is False
