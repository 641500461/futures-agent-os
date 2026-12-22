"""Independent canonical owner cutover probes; isolated synthetic facts only."""

import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_arch_007_producer_postgresql import setup as _producer_setup, move, claim  # noqa: E402
from test_arch_004_plan_owner_postgresql import setup as owner_setup, simulation_db  # noqa: E402,F401
from test_grok_002_simulation_postgresql import _proposal  # noqa: E402
from arch004_market_fixture import _market, at  # noqa: E402
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor  # noqa: E402
from futures_agent_os.decision.producer_fence import (  # noqa: E402
    transition,
    claim_for_strategy,
    LEGACY_PRODUCER,
    INTERNAL_PRODUCER,
)
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation  # noqa: E402


@pytest.fixture(name="producer")
def producer_fixture(request):
    yield from _producer_setup.__wrapped__(request)


def test_real_queued_legacy_no_trade_is_fenced_after_handoff(producer):
    engine, _, intent, current, _ = producer
    move(engine, intent, producer=LEGACY_PRODUCER)
    market = current[0].market
    key = "review-old-queued-" + uuid4().hex
    with engine.begin() as c:
        OperatorPort().submit(
            c,
            "proposal.submit",
            key,
            {
                "snapshot_id": str(market.snapshot_id),
                "snapshot_sha256": market.expected_content_sha256,
                "action": "NO_TRADE",
                "reason": "synthetic old producer queued before handoff",
            },
            now=market.as_of.value,
        )
    move(engine, intent, 1, "internal-v2")
    with engine.begin() as c:
        OperatorProcessor(snapshot_provider=lambda: market, constitution=current[0].constitution).process_pending(
            c, now=market.as_of.value
        )
        result = (
            c.execute(text("SELECT * FROM fao.grok_operator_command WHERE request_id=:key"), {"key": key})
            .mappings()
            .one()
        )
        assert result["status"] == "FAILED" and result["error_code"] == "PRODUCER_FENCED"
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.grok_simulation_decision WHERE request_key=:key"), {"key": key}
            ).scalar_one()
            == 0
        )


def test_unmapped_legacy_direct_owner_cannot_bypass_installed_account_fence(producer):
    engine, _, intent, current, sim = producer
    move(engine, intent)
    market = current[0].market
    with pytest.raises(ValueError, match="PRODUCER_SCOPE_UNBOUND"):
        with engine.begin() as c:
            sim.accept_proposal(
                c,
                request_key="review-unmapped-owner",
                proposal=_proposal(market),
                snapshot=market,
                constitution=current[0].constitution,
                now=market.as_of,
            )
    with engine.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_strategy_aliases_resolve_same_generation_and_same_account_budget(producer):
    engine, _, intent, _, _ = producer
    move(engine, intent)
    with engine.connect() as c:
        first = claim_for_strategy(c, intent.plan.account_id.value, "strategy:test")
        alias = claim_for_strategy(c, intent.plan.account_id.value, "grok-bot-discretionary-v1")
        assert first == alias and first["producer_id"] == INTERNAL_PRODUCER
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.risk_budget_authority WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            ).scalar_one()
            == 1
        )
    with pytest.raises(ValueError, match="STRATEGY_ALREADY_BOUND"):
        with engine.begin() as c:
            transition(
                c,
                account_id=intent.plan.account_id.value,
                decision_scope="another-scope",
                strategies=("strategy:test",),
                expected_generation=0,
                producer_id=INTERNAL_PRODUCER,
                config_version="other-version",
                state="ACTIVE",
                evidence_ref="review:alias-conflict",
            )
    with engine.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM fao.arch_producer_binding WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            ).scalar_one()
            == 1
        )


def test_restart_after_paused_rollback_preserves_filled_lot_hard_stop(producer):
    engine, runtime, intent, current, sim = producer
    move(engine, intent)
    result = runtime.submit(
        "review-cutover-open", intent, now=current[0].market.as_of, producer_claim=claim(engine, intent)
    )
    assert result["outcome"] == "RESOLVED", result
    opening = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(opening, now=opening.as_of)) == 1
    with engine.connect() as c:
        before = dict(c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one())
    move(engine, intent, 1, "rollback-v1", "PAUSED_NEW_OPEN")
    with engine.connect() as c:
        assert dict(c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one()) == before
        assert c.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one()
    after_restart = PersistentSimulation()
    stop = _market(at(17), at(18), bid="5988", ask="5990", same_rule_as=opening)
    with engine.begin() as c:
        assert len(after_restart.consume_snapshot(c, stop, stop.as_of)) == 1
        state = sim.state(c)
        assert state.positions == () and state.conservation_residual == 0
