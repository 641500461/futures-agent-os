"""Independent research facts from real canonical partial fills/reservations."""

import json
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests/integration"))
sys.path.insert(0, str(ROOT / "tests/contract"))
from test_arch_007_owner_research_postgresql import read  # noqa: E402
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move, claim  # noqa: E402,F401
from futures_agent_os.accounting_settlement.persistent_simulation import ContinuousSimulationConfig  # noqa: E402
from futures_agent_os.shared_kernel import canonical_sha256, EntityId, RecordedAt  # noqa: E402
from futures_agent_os.decision.postgres_repository import PostgresAutonomyRepository  # noqa: E402
from arch004_market_fixture import _market  # noqa: E402


def test_real_partial_fill_reports_only_remaining_pending_margin(request):
    value = request.getfixturevalue("producer_setup")
    db, owner, intent, current, _ = value
    move(db, intent)
    config = ContinuousSimulationConfig(maximum_lots_per_contract=Decimal(4))
    with db.begin() as c:
        c.execute(
            text("UPDATE fao.grok_simulation_account SET config=CAST(:value AS jsonb),config_sha256=:sha"),
            {"value": json.dumps(config.payload()), "sha": canonical_sha256(config.payload())},
        )
    result = owner.submit(
        "independent-ownerfacts-partial", intent, now=current[0].market.as_of, producer_claim=claim(db, intent)
    )
    assert result["outcome"] == "RESOLVED" and result["resolved"]["quantity"] == "4"
    now = datetime.now(UTC)
    quote = _market(
        RecordedAt.from_datetime(now - timedelta(milliseconds=1)),
        RecordedAt.from_datetime(now),
        same_rule_as=current[0].market,
        ask_size="1",
    )
    assert len(owner.market_event(quote, now=quote.as_of)) == 1
    facts, _, _ = read(value)
    with db.connect() as c:
        order = (
            c.execute(text("SELECT * FROM fao.grok_simulation_order WHERE status='PARTIALLY_FILLED'")).mappings().one()
        )
        lot = c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one()
        equity = c.execute(
            text(
                "SELECT equity FROM fao.grok_simulation_equity_mark ORDER BY valued_at DESC LIMIT1".replace(
                    "LIMIT1", "LIMIT 1"
                )
            )
        ).scalar_one()
    exposure = facts["portfolio_facts"]["exposures"][intent.plan.instrument]
    assert Decimal(exposure["open_quantity"]) == lot["quantity"] == 1
    assert Decimal(exposure["pending_open_quantity"]) == order["quantity"] - order["filled_quantity"] == 3
    assert Decimal(exposure["pending_margin"]) == order["reserved_margin"] * Decimal(3) / Decimal(4)
    assert Decimal(exposure["position_margin"]) == lot["margin"]
    assert Decimal(facts["portfolio_facts"]["equity"]) == equity
    assert facts["risk_facts"]["reserved_risk"] == "0"
    assert any(x["status"] == "CONSUMED" for x in facts["risk_facts"]["reservation_state_refs"])


def test_actual_domain_held_reservation_counts_until_expiry_without_fake_rows(request):
    value = request.getfixturevalue("producer_setup")
    db, _, intent, current, _ = value
    move(db, intent)
    facts = current[0]
    plan = replace(intent.plan, plan_id=EntityId.new("trade_plan"), quantity=Decimal(1))
    basis, reservation = uuid4(), uuid4()
    basis_hash = canonical_sha256({"fixture": "independent-domain-basis", "id": str(basis)})
    reservation_hash = canonical_sha256({"fixture": "independent-domain-reservation", "id": str(reservation)})
    now = datetime.now(UTC)
    expiry = now + timedelta(seconds=3)
    repo = PostgresAutonomyRepository()
    with db.begin() as c:
        assert (
            repo.issue_mandate_basis(
                c,
                basis_id=basis,
                mandate_id=facts.mandate.mandate_id.value,
                mandate_version=facts.mandate.version,
                plan_id=plan.plan_id.value,
                plan_version=plan.version,
                plan_sha256=plan.plan_hash,
                account_id=plan.account_id.value,
                instrument_id=plan.instrument,
                strategy_id=plan.strategy_ref,
                session_id="DAY",
                action="OPEN",
                quantity=plan.quantity,
                mandate_sha256=facts.mandate.authorization_hash,
                scope_sha256=facts.mandate.scope.sha256,
                basis_sha256=basis_hash,
                expires_at=now + timedelta(seconds=30),
                now=now,
                actor="service:independent-review",
            )
            == basis
        )
        assert repo.reserve_risk_budget(
            c,
            reservation_id=reservation,
            reservation_sha256=reservation_hash,
            account_id=plan.account_id.value,
            plan_id=plan.plan_id.value,
            plan_version=plan.version,
            plan_sha256=plan.plan_hash,
            instrument_id=plan.instrument,
            strategy_id=plan.strategy_ref,
            session_id="DAY",
            basis_id=basis,
            basis_sha256=basis_hash,
            constitution_ref=facts.constitution.ref,
            constitution_version=facts.constitution.version,
            constitution_sha256=facts.constitution.content_hash,
            risk_dimensions={"scenario": "explicit-isolated-review"},
            quantity=plan.quantity,
            worst_case_loss=Decimal(165),
            margin=Decimal("10801.8"),
            expires_at=expiry,
            now=now,
        )
    before, _, _ = read(value)
    assert before["risk_facts"]["reserved_risk"] == "165" and Decimal(before["risk_facts"]["available_risk"]) == 835
    time.sleep(max(0, (expiry - datetime.now(UTC)).total_seconds()) + 0.02)
    after, _, _ = read(value)
    assert after["risk_facts"]["reserved_risk"] == "0" and Decimal(after["risk_facts"]["available_risk"]) == 1000
    assert after["portfolio_facts"]["positions"] == []
