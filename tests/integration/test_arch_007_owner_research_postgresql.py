"""Canonical owner facts observed at one explicit RR research cutoff."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import pytest
from sqlalchemy import text
from futures_agent_os.agent_orchestration.arch_shadow import SourceQuoteReader
from futures_agent_os.agent_orchestration.arch_experts import _owner_facts_valid
from futures_agent_os.agent_orchestration.owner_research import OwnerResearchProjection
from futures_agent_os.shared_kernel import RecordedAt
from test_arch_002_shadow_postgresql import _event
from test_arch_007_producer_postgresql import setup as producer_setup, owner_setup, simulation_db, move, claim  # noqa:F401


@pytest.fixture
def setup(request):
    return request.getfixturevalue("producer_setup")


def read(value, projection=None, event=None):
    db, _, intent, current, _ = value
    now = datetime.now(UTC)
    event = event or replace(
        _event(now), account_id=str(intent.plan.account_id), decision_scope="test", instrument=intent.plan.instrument
    )
    projection = projection or OwnerResearchProjection(
        account_id=intent.plan.account_id,
        decision_scope="test",
        strategy_ref="strategy:test",
        constitution=current[0].constitution,
    )
    values = SourceQuoteReader(db, owner_projection=projection).read(event, now - timedelta(seconds=2))
    snapshot = {**values, "account_id": event.account_id, "decision_scope": event.decision_scope}
    return snapshot, event, projection


def test_zero_lot_actual_cash_risk_cutoff_and_pause_health_not_authority(setup):
    db, _, intent, _, _ = setup
    move(db, intent)
    with db.begin() as c:
        c.execute(text("UPDATE fao.grok_operator_control SET paused=true,updated_at=clock_timestamp()"))
        c.execute(text("UPDATE fao.autonomy_health_permit SET permits=false"))
    facts, event, _ = read(setup)
    cutoff = datetime.fromisoformat(facts["snapshot_at"])
    assert facts["owner_facts_status"] == "AVAILABLE"
    assert facts["trade_review_inputs"] == []
    assert facts["portfolio_facts"]["cash"] == facts["portfolio_facts"]["equity"] == "1000000"
    assert facts["portfolio_facts"]["positions"] == []
    assert facts["risk_facts"]["reserved_risk"] == "0" and facts["risk_facts"]["available_risk"] == "1000"
    assert facts["risk_facts"]["risk_status"] == "APPROVE"
    assert (
        facts["risk_facts"]["control"]["paused"]
        and not facts["risk_facts"]["last_admission_evaluation"]["stored_health_permit"]["permits"]
    )
    assert facts["risk_facts"]["execution_authority"] is False
    assert facts["source_read_snapshot"]["isolation"] == "REPEATABLE_READ_READ_ONLY"
    for field in ("portfolio_facts", "risk_facts"):
        assert _owner_facts_valid(facts[field], field, facts, cutoff)
    assert event.scheduled_for < cutoff and facts["source_read_snapshot"]["cutoff"] == facts["snapshot_at"]


def enter(value):
    from arch004_market_fixture import _market

    db, owner, intent, current, _ = value
    accepted = owner.submit("owner-facts-open", intent, now=current[0].market.as_of, producer_claim=claim(db, intent))
    assert accepted["outcome"] == "RESOLVED", accepted
    now = datetime.now(UTC)
    quote = _market(
        RecordedAt.from_datetime(now - timedelta(milliseconds=1)),
        RecordedAt.from_datetime(now),
        same_rule_as=current[0].market,
    )
    assert owner.market_event(quote, now=quote.as_of)
    return quote


def test_positions_canonical_mark_cash_fees_versions_and_consumed_not_held(setup):
    db, _, intent, _, _ = setup
    move(db, intent)
    enter(setup)
    facts, _, _ = read(setup)
    p = facts["portfolio_facts"]
    r = facts["risk_facts"]
    assert len(p["positions"]) == 1 and p["positions"][0]["position_version"] == 1
    assert Decimal(p["fees"]) > 0 and Decimal(p["cash"]) < Decimal("1000000")
    with db.connect() as c:
        mark = (
            c.execute(
                text(
                    "SELECT * FROM fao.grok_simulation_equity_mark WHERE account_id=:id ORDER BY valued_at DESC LIMIT 1"
                ),
                {"id": intent.plan.account_id.value},
            )
            .mappings()
            .one()
        )
        assert Decimal(p["equity"]) == mark["equity"] and p["valuation_basis"] == mark["valuation_basis"]
    assert r["reserved_risk"] == "0" and r["position_stop_risk_at_basis"] != "0"
    assert any(v["status"] == "CONSUMED" for v in r["reservation_state_refs"])


@pytest.mark.parametrize(
    "failure", ["missing_mark", "stale_mark", "future_mark", "future_account", "risk_authority_missing", "wrong_scope"]
)
def test_unavailable_future_or_stale_truth_is_not_synthetic_zero(setup, failure):
    db, _, intent, _, _ = setup
    move(db, intent)
    enter(setup)
    with db.begin() as c:
        if failure == "missing_mark":
            c.execute(text("DELETE FROM fao.grok_simulation_equity_mark"))
        if failure == "stale_mark":
            c.execute(text("UPDATE fao.grok_simulation_equity_mark SET as_of=clock_timestamp()-interval '31 seconds'"))
        if failure == "future_mark":
            c.execute(
                text("UPDATE fao.grok_simulation_equity_mark SET valued_at=clock_timestamp()+interval '1 minute'")
            )
        if failure == "future_account":
            c.execute(text("UPDATE fao.grok_simulation_account SET updated_at=clock_timestamp()+interval '1 minute'"))
        if failure == "risk_authority_missing":
            c.execute(
                text("DELETE FROM fao.risk_budget_authority WHERE account_id=:id"), {"id": intent.plan.account_id.value}
            )
    event = None
    if failure == "wrong_scope":
        event = replace(
            _event(datetime.now(UTC)),
            account_id=str(intent.plan.account_id),
            decision_scope="wrong",
            instrument=intent.plan.instrument,
        )
    values, _, _ = read(setup, event=event)
    assert values["owner_facts_missing"]
    assert "risk_facts" not in values
    if failure != "risk_authority_missing":
        assert "portfolio_facts" not in values


def test_rr_cutoff_excludes_later_account_commit_without_backdating(setup):
    db, _, intent, current, _ = setup
    move(db, intent)
    projector = OwnerResearchProjection(
        account_id=intent.plan.account_id,
        decision_scope="test",
        strategy_ref="strategy:test",
        constitution=current[0].constitution,
    )

    def after_snapshot(c, event, cutoff):
        with db.begin() as other:
            other.execute(
                text("UPDATE fao.grok_simulation_account SET cash=cash-1,fees=fees+1,updated_at=clock_timestamp()")
            )
        return projector(c, event, cutoff)

    facts, _, _ = read(setup, after_snapshot)
    assert facts["portfolio_facts"]["cash"] == "1000000" and facts["portfolio_facts"]["fees"] == "0"
    with db.connect() as c:
        assert c.execute(text("SELECT cash FROM fao.grok_simulation_account")).scalar_one() == Decimal("999999")


def test_partial_fill_pending_margin_matches_canonical_remaining_fraction(setup):
    from futures_agent_os.shared_kernel import canonical_sha256
    import json

    db, _, intent, _, _ = setup
    with db.begin() as c:
        config = dict(c.execute(text("SELECT config FROM fao.grok_simulation_account")).scalar_one())
        config["maximum_lots_per_contract"] = "4"
        c.execute(
            text(
                "UPDATE fao.grok_simulation_account SET config=CAST(:config AS jsonb),config_sha256=:sha,updated_at=clock_timestamp()"
            ),
            {"config": json.dumps(config), "sha": canonical_sha256(config)},
        )
    move(db, intent)
    enter(setup)
    facts, _, _ = read(setup)
    position = facts["portfolio_facts"]["positions"][0]
    pending = facts["portfolio_facts"]["pending_orders"][0]
    assert Decimal(pending["quantity"]) == 4 and Decimal(pending["filled_quantity"]) == 1
    exposure = facts["portfolio_facts"]["exposures"][intent.plan.instrument]
    assert Decimal(exposure["pending_open_quantity"]) == 3
    assert Decimal(exposure["pending_margin"]) == Decimal(pending["reserved_margin"]) * Decimal(3) / 4
    assert Decimal(exposure["position_margin"]) == Decimal(position["margin"])
    assert facts["risk_facts"]["reserved_risk"] == "0"
    assert (
        Decimal(facts["risk_facts"]["pending_open_approved_risk_cap"])
        == Decimal(pending["approved_loss_cap"]) * Decimal(3) / 4
    )


def test_actual_prepared_held_reservation_uses_canonical_budget_definition(setup, monkeypatch):
    from futures_agent_os.decision.postgres_repository import PostgresAutonomyRepository

    db, owner, intent, current, _ = setup
    move(db, intent)
    captured = {}

    def before_commit(self, connection, **kwargs):
        captured.update(kwargs)
        return False

    monkeypatch.setattr(PostgresAutonomyRepository, "persist_submission_chain", before_commit)
    rejected = owner.submit(
        "research-held-prepared", intent, now=current[0].market.as_of, producer_claim=claim(db, intent)
    )
    assert rejected["outcome"] == "REJECT" and captured
    monkeypatch.undo()
    keys = (
        "basis",
        "reservation",
        "receipt",
        "constitution_ref",
        "constitution_version",
        "constitution_hash",
        "mandate",
        "approval",
        "now",
    )
    with db.begin() as c:
        assert PostgresAutonomyRepository().persist_prepared_chain(c, **{k: captured[k] for k in keys})
    facts, _, _ = read(setup)
    held = Decimal(facts["risk_facts"]["reserved_risk"])
    assert held == captured["reservation"].worst_case_loss and held > 0
    assert Decimal(facts["risk_facts"]["available_risk"]) == Decimal("1000") - held
    with db.begin() as c:
        c.execute(
            text(
                "UPDATE fao.risk_budget_reservation SET expires_at=created_at+interval '1 microsecond' WHERE account_id=:id"
            ),
            {"id": intent.plan.account_id.value},
        )
    expired, _, _ = read(setup)
    assert expired["risk_facts"]["reserved_risk"] == "0"


@pytest.mark.parametrize("online", [True, False])
def test_last_health_evaluation_is_readonly_and_actual_jit_admission_rechecks(setup, online):
    from test_arch_007_health_postgresql import seed
    from futures_agent_os.adapters.arch_plan_runtime import BoundPlanRuntime
    from futures_agent_os.adapters.internal_health import refresh_internal_health
    from futures_agent_os.learning_review.arch_learning import normalized

    db, runtime, intent, current, _ = setup
    move(db, intent)
    seed(db)
    if not online:
        with db.begin() as c:
            c.execute(text("UPDATE fao.grok_simulation_service SET status='STOPPED'"))
    with db.connect() as c:
        before = dict(
            c.execute(
                text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            )
            .mappings()
            .one()
        )
    projected, _, _ = read(setup)
    risk = projected["risk_facts"]
    assert "health" not in risk and risk["execution_authority"] is False
    evaluation = risk["last_admission_evaluation"]
    assert evaluation["record_type"] == "LAST_ADMISSION_EVALUATION"
    assert evaluation["stored_health_permit"] == normalized(before)
    assert evaluation["stored_health_permit"]["permits"] is False
    assert evaluation["current_intent_health"] == "NOT_EVALUATED"
    assert evaluation["evaluation_mode"] == "JIT_ON_COMPLETE_INTENT"
    with db.connect() as c:
        assert (
            dict(
                c.execute(
                    text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                    {"id": intent.plan.account_id.value},
                )
                .mappings()
                .one()
            )
            == before
        )

    def facts(c, t):
        return refresh_internal_health(c, runtime.read_facts(c, t), strategy_ref="strategy:test")

    owner = BoundPlanRuntime(
        db, account_id=intent.plan.account_id.value, decision_scope="test", config_version="v1", read_facts=facts
    )
    result = owner.submit(
        "jit-after-research-health", intent, now=current[0].market.as_of, producer_claim=claim(db, intent)
    )
    if online:
        assert result["outcome"] == "RESOLVED", result
        with db.connect() as c:
            actual = (
                c.execute(
                    text("SELECT * FROM fao.autonomy_health_permit WHERE account_id=:id"),
                    {"id": intent.plan.account_id.value},
                )
                .mappings()
                .one()
            )
            assert actual["permits"] and actual["state_version"] > before["state_version"]
            assert actual["recorded_at"] > before["recorded_at"]
    else:
        assert result["outcome"] != "RESOLVED"
        with db.connect() as c:
            assert c.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
            assert not c.execute(
                text("SELECT permits FROM fao.autonomy_health_permit WHERE account_id=:id"),
                {"id": intent.plan.account_id.value},
            ).scalar_one()
    assert evaluation["stored_health_permit"] == normalized(before)  # frozen old false never rewritten
