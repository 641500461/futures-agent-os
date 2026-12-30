"""GROK-006 closed episode lineage and proposal-only learning artifacts."""

from __future__ import annotations

import os
import sys
import json
import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.research_experiment.mvp_r_003 import ExperimentResultPacket, FinalVerdict, ResearchFinalVerdict
from futures_agent_os.learning_review.grok_candidate_validation import registered_baseline_ref
from futures_agent_os.shared_kernel import EntityId, RecordedAt, canonical_sha256

from test_grok_002_simulation_postgresql import _market, at

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from run_grok_learning_experiment import _freeze, candidate_validation_binding, persist  # noqa: E402

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL")


def _accepted_research_artifact(original):
    artifact = copy.deepcopy(original)
    result = ExperimentResultPacket.hydrate(artifact["result"])
    runs = []
    for run in result.tool_runs:
        if run.tool == "walk_forward_test":
            metrics = dict(run.metrics)
            metrics.update(
                {
                    "positive_fold_ratio": "0.8",
                    "oos_daily_close_proxy_max_drawdown_ratio": "0.1",
                    "oos_daily_close_proxy_max_drawdown_ratio_unit": "ratio",
                    "oos_daily_close_proxy_max_drawdown_method": "additive_oos_daily_close_net_return.v1",
                }
            )
            run = replace(run, metrics=tuple(sorted(metrics.items())))
        runs.append(run)
    result = replace(result, tool_runs=tuple(runs))
    verdict = ResearchFinalVerdict.hydrate(artifact["verdict"])
    artifact["result"] = result.to_dict()
    artifact["verdict"] = replace(verdict, verdict=FinalVerdict.ACCEPT, result_refs=(result.identity,)).to_dict()
    artifact["content_sha256"] = canonical_sha256(
        _freeze({key: value for key, value in artifact.items() if key not in {"content_sha256", "recorded_at"}})
    )
    return artifact


@pytest.fixture
def db():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    _clear(engine)
    try:
        yield engine
    finally:
        _clear(engine)
        engine.dispose()


def _clear(engine):
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(text("DELETE FROM fao.grok_learning_upgrade_suggestion"))
        connection.execute(text("DELETE FROM fao.grok_learning_validation"))
        connection.execute(text("DELETE FROM fao.grok_learning_strategy_baseline"))
        connection.execute(text("DELETE FROM fao.grok_learning_experiment"))
        for table in ("feedback", "lesson_candidate", "trade_review", "source_fact", "episode"):
            connection.execute(text(f"DELETE FROM fao.grok_learning_{table}"))
        for table in ("work", "review", "context", "control", "outbox", "task", "command"):
            connection.execute(text(f"DELETE FROM fao.grok_operator_{table}"))
        connection.execute(text("DELETE FROM fao.grok_simulation_outage"))
        connection.execute(text("DELETE FROM fao.grok_simulation_service"))
        if connection.execute(text("SELECT to_regclass('fao.grok_daily_price_limit') IS NOT NULL")).scalar_one():
            connection.execute(text("DELETE FROM fao.grok_daily_price_limit_conflict"))
            connection.execute(text("DELETE FROM fao.grok_daily_price_limit"))
        for table in (
            "equity_mark",
            "market_mark",
            "ledger",
            "lot",
            "fill",
            "market_event",
            "decision",
            "order",
            "account",
        ):
            connection.execute(text(f"DELETE FROM fao.grok_simulation_{table}"))


def _closed_bot_episode(db):
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
    )
    simulation = PersistentSimulation()
    worker = OperatorProcessor(snapshot_provider=lambda: strong, constitution=constitution)
    port = OperatorPort()
    with db.begin() as connection:
        simulation.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        port.submit(
            connection,
            "proposal.submit",
            "bot-open-1",
            {
                "snapshot_id": str(strong.snapshot_id),
                "snapshot_sha256": strong.expected_content_sha256,
                "action": "OPEN",
                "direction": "LONG",
                "strategy_version": "grok-bot-discretionary-v1",
                "thesis": "synthetic test quote imbalance",
                "invalidation": "imbalance ends",
                "target_risk": "100",
                "exit_intent": "owner stop",
                "stop_condition": "owner stop",
                "max_loss": "100",
                "target_exposure": "1",
            },
            strong.as_of.value,
        )
        worker.process_pending(connection, now=strong.as_of.value)
        task = port.task(connection, str(EntityId.deterministic("operator_task", "bot-open-1")))
        assert task["result"]["decision"] == "TRADE"
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=strong,
    )
    with db.begin() as connection:
        assert len(simulation.consume_snapshot(connection, opening, opening.as_of)) == 1
    exiting = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC)),
        bid="5998.0",
        ask="6000.0",
        same_rule_as=strong,
    )
    with db.begin() as connection:
        fills = simulation.consume_snapshot(connection, exiting, exiting.as_of)
        assert len(fills) == 1
        worker.publish_fill_tasks(connection, fills, exiting.as_of.value)
    return str(fills[0].fill_id), exiting.as_of.value


def test_closed_bot_episode_review_candidate_and_feedback_are_separate_from_owner_facts(db):
    fill_id, now = _closed_bot_episode(db)
    artifact = json.loads((ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text())
    port = OperatorPort()
    worker = OperatorProcessor()
    with db.begin() as connection:
        context = port.reviews(connection, fill_id)["result"]["reviews"][0]["episode"]
        assert context["ready"] is True
        assert Decimal(context["realized_pnl"]) == Decimal("-45")
        facts = context["review_facts"]
        assert context["review_facts_total"] == 7
        assert context["review_facts_truncated"] is False
        proposal_fact = next(fact for fact in facts if fact["source_kind"] == "BOT")
        assert proposal_fact["payload"]["proposal"]["thesis"] == "synthetic test quote imbalance"
        assert set(proposal_fact["payload"]) == {"proposal", "proposal_sha256", "strategy_lineage"}
        assert context["strategy_lineage"] == {
            "proposal_direction": "LONG",
            "strategy_version": "grok-bot-discretionary-v1",
            "research_baseline_ref": None,
        }
        decision_fact = next(
            fact for fact in facts if fact["source_kind"] == "SYSTEM" and fact["event_type"] == "DECISION"
        )
        assert decision_fact["payload"]["market_context"]["snapshot_id"].startswith("market_snapshot_")
        assert (
            decision_fact["payload"]["market_context"]["snapshot_sha256"] == decision_fact["payload"]["snapshot_sha256"]
        )
        assert decision_fact["payload"]["market_context"]["quality"] == "Q4_EXECUTION"
        assert decision_fact["payload"]["owner_risk"]["approved_quantity"] == context["entry_quantity"]
        assert decision_fact["payload"]["owner_risk"]["stop_price"] == context["stop_price"]
        assert decision_fact["payload"]["strategy_lineage"] == context["strategy_lineage"]
        execution = [fact for fact in facts if fact["event_type"] == "EXECUTION"]
        assert len(execution) == 2
        assert execution[-1]["payload"]["trigger"] == "PROTECTIVE_STOP"
        assert execution[-1]["payload"]["stop_price"] == context["stop_price"]
        assert all(fact["payload"]["strategy_lineage"] == context["strategy_lineage"] for fact in execution)
        accounting = [fact for fact in facts if fact["event_type"] == "ACCOUNTING"]
        assert len(accounting) == 3
        assert {fact["payload"]["entry_type"] for fact in accounting} == {"FEE", "REALIZED_PNL"}
        fill_fees = connection.execute(
            text("""SELECT sum(f.fee) FROM fao.grok_simulation_fill f
                WHERE f.fill_id=:exit OR f.fill_id=:entry"""),
            {"exit": EntityId.parse(fill_id).value, "entry": EntityId.parse(context["entry_fill_id"]).value},
        ).scalar_one()
        assert Decimal(context["fees"]) == fill_fees
        assert Decimal(context["net_pnl"]) == Decimal("-45") - fill_fees
        episode_id = context["episode_id"]
        before = connection.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one()
        port.submit(connection, "tasks.claim", "claim-review", {"kind": "TRADE_REVIEW"}, now)
        worker.process_pending(connection, now=now)
        claim = port.task(connection, str(EntityId.deterministic("operator_task", "claim-review")))
        assert claim["result"]["work"]["payload"]["episode_id"] == episode_id
        payload = {
            "episode_id": episode_id,
            "fill_id": fill_id,
            "claim_request_id": "claim-review",
            "judgment": {
                "process_quality": "MIXED",
                "outcome_quality": "POOR",
                "execution_quality": "GOOD",
                "market_path_quality": "UNKNOWN",
                "findings": ["Protected exit followed the stop"],
                "cause_hypotheses": ["Test whether signal decays after entry"],
                "observation": "Loss occurred despite intended protection",
                "lesson_candidate": {
                    "statement": "Inspect signal decay before entry",
                    "evidence_requirements": ["Out-of-sample replay"],
                    "scope": [context["instrument"], "scenario:quote-imbalance"],
                    "confidence": "0.4",
                    "expiry_policy": "Expire after 30 trading days",
                    "validation_plan": json.dumps(candidate_validation_binding(artifact), sort_keys=True),
                },
            },
        }
        port.submit(
            connection, "review.submit", "stale-typed-review", {**payload, "claim_request_id": "wrong-claim"}, now
        )
        worker.process_pending(connection, now=now)
        stale = port.task(connection, str(EntityId.deterministic("operator_task", "stale-typed-review")))
        assert stale["error_code"] == "WORK_CLAIM_EXPIRED"
        port.submit(connection, "review.submit", "typed-review-1", payload, now)
        worker.process_pending(connection, now=now)
        task = port.task(connection, str(EntityId.deterministic("operator_task", "typed-review-1")))
        assert task["status"] == "COMPLETED"
        assert task["result"]["episode_id"] == episode_id
        assert task["result"]["candidate_id"].startswith("lesson_candidate_")
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_source_fact")).scalar_one() == 7
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == before
        lesson = port.lessons(connection, instrument=context["instrument"])["result"]["lessons"][0]
        assert lesson["status"] == "CANDIDATE"
        assert lesson["activation_allowed"] is False
        connection.execute(
            text("""INSERT INTO fao.grok_learning_experiment
            (content_sha256,research_episode_id,candidate_id,instrument,dataset_manifest_sha256,
             source_code_ref,verdict,payload,recorded_at)
            VALUES (:sha,'synthetic-research-1',:candidate,:instrument,:dataset,'test:declared','DEFER','{}'::jsonb,:now)"""),
            {
                "sha": "b" * 64,
                "candidate": EntityId.parse(lesson["candidate_id"]).value,
                "instrument": context["instrument"],
                "dataset": "c" * 64,
                "now": now,
            },
        )
        linked = port.lessons(connection, instrument=context["instrument"])["result"]["lessons"][0]
        assert linked["experiments"][0]["verdict"] == "DEFER"
        assert linked["status"] == "CANDIDATE"
        port.submit(
            connection,
            "feedback.submit",
            "user-correction-1",
            {
                "source_ref": "local-user-note:1",
                "episode_id": episode_id,
                "feedback": {"kind": "CORRECTION", "text": "Test a wider entry filter"},
            },
            now,
        )
        worker.process_pending(connection, now=now)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_feedback")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == before
        assert port.submit(connection, "review.submit", "typed-review-1", payload, now)["status"] == "COMPLETED"
    unrelated = {**artifact, "research_episode_id": "r003-unrelated-ag"}
    unrelated["content_sha256"] = canonical_sha256(
        _freeze({k: v for k, v in unrelated.items() if k not in {"content_sha256", "recorded_at"}})
    )
    with pytest.raises(ValueError, match="validation binding does not match"):
        persist(unrelated, DATABASE_URL, lesson["candidate_id"])
    persist(artifact, DATABASE_URL, lesson["candidate_id"])
    validation_now = datetime.fromisoformat(artifact["recorded_at"].replace("Z", "+00:00")) + timedelta(seconds=1)
    with db.begin() as connection:
        port.submit(
            connection,
            "lesson.validate",
            "future-experiment-validation",
            {"candidate_id": lesson["candidate_id"], "experiment_sha256": artifact["content_sha256"]},
            now,
        )
        worker.process_pending(connection, now=now)
        premature = port.task(connection, str(EntityId.deterministic("operator_task", "future-experiment-validation")))
        assert premature["error_code"] == "EXPERIMENT_NOT_AVAILABLE"
        port.submit(
            connection,
            "lesson.validate",
            "validate-rejected-hypothesis",
            {"candidate_id": lesson["candidate_id"], "experiment_sha256": artifact["content_sha256"]},
            validation_now,
        )
        worker.process_pending(connection, now=validation_now)
        validated = port.task(connection, str(EntityId.deterministic("operator_task", "validate-rejected-hypothesis")))
        assert validated["status"] == "COMPLETED"
        assert validated["result"]["verdict"] == "REJECT"
        assert "OOS_BELOW_MINIMUM" in validated["result"]["reason_codes"]
        assert validated["result"]["lesson_activated"] is False
        validation_id = validated["result"]["validation_id"]
        port.submit(
            connection,
            "strategy.upgrade.propose",
            "reject-cannot-upgrade",
            {
                "candidate_id": lesson["candidate_id"],
                "validation_id": validation_id,
                "recommendation": "PROPOSE_VERSION",
                "baseline_strategy_ref": f"strategy-version://{'a' * 64}",
                "config_changes": {"entry_threshold": "0.2"},
                "rationale": "Try a stricter entry",
            },
            validation_now,
        )
        worker.process_pending(connection, now=validation_now)
        blocked = port.task(connection, str(EntityId.deterministic("operator_task", "reject-cannot-upgrade")))
        assert blocked["error_code"] == "VALIDATION_NOT_PASSED"
        port.submit(
            connection,
            "strategy.upgrade.propose",
            "research-more-suggestion",
            {
                "candidate_id": lesson["candidate_id"],
                "validation_id": validation_id,
                "recommendation": "RESEARCH_MORE",
                "baseline_strategy_ref": f"strategy-version://{'a' * 64}",
                "config_changes": {},
                "rationale": "Out of sample evidence failed",
            },
            validation_now,
        )
        worker.process_pending(connection, now=validation_now)
        suggested = port.task(connection, str(EntityId.deterministic("operator_task", "research-more-suggestion")))
        assert suggested["status"] == "COMPLETED"
        assert suggested["result"]["activation_allowed"] is False
        linked = OperatorPort().lessons(connection, instrument=context["instrument"])["result"]["lessons"][0]
        assert any(item["content_sha256"] == artifact["content_sha256"] for item in linked["experiments"])
        assert linked["status"] == "CANDIDATE"
        assert linked["validations"][0]["verdict"] == "REJECT"
        assert linked["upgrade_suggestions"][0]["recommendation"] == "RESEARCH_MORE"
        assert linked["upgrade_suggestions"][0]["activation_allowed"] is False
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_upgrade_suggestion")).scalar_one() == 1
    accepted_artifact = _accepted_research_artifact(artifact)
    persist(accepted_artifact, DATABASE_URL, lesson["candidate_id"])
    with db.begin() as connection:
        port.submit(
            connection,
            "lesson.validate",
            "validate-accepted-hypothesis",
            {"candidate_id": lesson["candidate_id"], "experiment_sha256": accepted_artifact["content_sha256"]},
            validation_now,
        )
        worker.process_pending(connection, now=validation_now)
        accepted = port.task(connection, str(EntityId.deterministic("operator_task", "validate-accepted-hypothesis")))
        assert accepted["status"] == "COMPLETED", accepted
        assert accepted["result"]["verdict"] == "PASS"
        passed_validation_id = accepted["result"]["validation_id"]
        wrong_baseline = {
            "candidate_id": lesson["candidate_id"],
            "validation_id": passed_validation_id,
            "recommendation": "PROPOSE_VERSION",
            "baseline_strategy_ref": registered_baseline_ref(artifact),
            "config_changes": {"entry_threshold": "0.2"},
            "rationale": "Test a stricter registered research baseline",
        }
        port.submit(connection, "strategy.upgrade.propose", "wrong-registered-baseline", wrong_baseline, validation_now)
        worker.process_pending(connection, now=validation_now)
        wrong = port.task(connection, str(EntityId.deterministic("operator_task", "wrong-registered-baseline")))
        assert wrong["error_code"] == "BASELINE_NOT_REGISTERED"
        proposal = {**wrong_baseline, "baseline_strategy_ref": registered_baseline_ref(accepted_artifact)}
        port.submit(connection, "strategy.upgrade.propose", "registered-baseline-proposal", proposal, validation_now)
        worker.process_pending(connection, now=validation_now)
        proposed = port.task(connection, str(EntityId.deterministic("operator_task", "registered-baseline-proposal")))
        assert proposed["status"] == "COMPLETED", proposed
        assert proposed["result"]["activation_allowed"] is False
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_upgrade_suggestion")).scalar_one() == 2


def test_missing_decision_source_blocks_complete_review_without_false_episode(db):
    strong = _market(at(13), at(14))
    simulation = PersistentSimulation()
    from test_grok_002_simulation_postgresql import _proposal

    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
    )
    with db.begin() as connection:
        simulation.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        simulation.accept_proposal(
            connection,
            request_key="unsourced-direct",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=strong,
    )
    exiting = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC)),
        bid="5998.0",
        ask="6000.0",
        same_rule_as=strong,
    )
    with db.begin() as connection:
        simulation.consume_snapshot(connection, opening, opening.as_of)
        fills = simulation.consume_snapshot(connection, exiting, exiting.as_of)
        context = OperatorPort().reviews(connection, str(fills[0].fill_id))["result"]["reviews"][0]["episode"]
        assert context["ready"] is False
        assert context["missing"] == ["DECISION_SOURCE_MISSING"]
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_episode")).scalar_one() == 0


def test_missing_original_market_context_blocks_complete_episode(db):
    fill_id, _ = _closed_bot_episode(db)
    with db.begin() as connection:
        connection.execute(
            text("""UPDATE fao.grok_operator_command SET result=result-'review_market_context'
                WHERE request_id='bot-open-1'""")
        )
        context = OperatorPort().reviews(connection, fill_id)["result"]["reviews"][0]["episode"]
        assert context["ready"] is False
        assert context["missing"] == ["MARKET_CONTEXT_MISSING"]


def test_legacy_fill_review_cannot_complete_work_or_block_typed_retry(db):
    fill_id, now = _closed_bot_episode(db)
    port = OperatorPort()
    worker = OperatorProcessor()
    with db.begin() as connection:
        port.submit(
            connection, "review.submit", "legacy-review", {"fill_id": fill_id, "judgment": {"summary": "done"}}, now
        )
        worker.process_pending(connection, now=now)
        task = port.task(connection, str(EntityId.deterministic("operator_task", "legacy-review")))
        assert task["error_code"] == "INVALID_INPUT"
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_review")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_trade_review")).scalar_one() == 0
        work = connection.execute(text("SELECT work_id,status FROM fao.grok_operator_work")).one()
        assert work.status == "PENDING"
        port.submit(connection, "tasks.claim", "legacy-claim", {"kind": "TRADE_REVIEW"}, now)
        worker.process_pending(connection, now=now)
        port.submit(
            connection,
            "tasks.complete",
            "legacy-complete",
            {
                "work_id": str(EntityId("agent_work_task", work.work_id)),
                "claim_request_id": "legacy-claim",
                "outcome": {"summary": "done"},
            },
            now,
        )
        worker.process_pending(connection, now=now)
        complete = port.task(connection, str(EntityId.deterministic("operator_task", "legacy-complete")))
        assert complete["error_code"] == "REVIEW_REQUIRED"
        context = port.reviews(connection, fill_id)["result"]["reviews"][0]["episode"]
        port.submit(
            connection,
            "review.submit",
            "typed-retry",
            {
                "episode_id": context["episode_id"],
                "fill_id": fill_id,
                "claim_request_id": "legacy-claim",
                "judgment": {
                    "process_quality": "UNKNOWN",
                    "outcome_quality": "UNKNOWN",
                    "execution_quality": "UNKNOWN",
                    "market_path_quality": "UNKNOWN",
                    "findings": ["Owner facts are complete"],
                    "cause_hypotheses": [],
                    "observation": "Cause unknown",
                },
            },
            now,
        )
        worker.process_pending(connection, now=now)
        assert (
            port.task(connection, str(EntityId.deterministic("operator_task", "typed-retry")))["status"] == "COMPLETED"
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "DELETE FROM fao.grok_simulation_ledger WHERE fill_id=:fill AND entry_type='REALIZED_PNL'",
        "UPDATE fao.grok_simulation_ledger SET amount=amount+1 WHERE fill_id=:fill AND entry_type='REALIZED_PNL'",
        "UPDATE fao.grok_simulation_ledger SET amount=amount+1 WHERE fill_id=:fill AND entry_type='FEE'",
        "UPDATE fao.grok_simulation_ledger SET currency='USD' WHERE fill_id=:fill AND entry_type='FEE'",
    ],
)
def test_episode_waits_for_exact_accounting_reconciliation(db, mutation):
    fill_id, _ = _closed_bot_episode(db)
    with db.begin() as connection:
        before = OperatorPort().reviews(connection, fill_id)["result"]["reviews"][0]["episode"]
        assert before["ready"] is True
        connection.execute(text(mutation), {"fill": EntityId.parse(fill_id).value})
        context = OperatorPort().reviews(connection, fill_id)["result"]["reviews"][0]["episode"]
        assert context["ready"] is False
        assert context["missing"] == ["ACCOUNTING_SOURCE_MISSING"]
        assert connection.execute(text("SELECT count(*) FROM fao.grok_learning_episode")).scalar_one() == 0
