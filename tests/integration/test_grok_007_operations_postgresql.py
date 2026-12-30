"""GROK-007 offline operations: report backlog order, routine cadence, and service guards."""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

import futures_agent_os.cli as cli
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.grok_operations import (
    build_daily_report,
    digest,
    publish_daily_reports,
    routine_projection,
)
from futures_agent_os.adapters.grok_operator import OperatorError, OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_service_control import LaunchdServiceControl, request_stop
from futures_agent_os.adapters.grok_simulation_runtime import SimulationRuntime
from futures_agent_os.adapters.grok_weekly_comparison import publish_weekly_reports
from futures_agent_os.cli import main
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from test_grok_002_simulation_postgresql import _market, _proposal, at
from test_grok_006_learning_postgresql import _closed_bot_episode

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL via FAO_DATABASE_URL")

TUE_CUTOFF = datetime(2026, 8, 25, 7, 30, tzinfo=UTC)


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
        for table in (
            "routine_run",
            "weekly_report",
            "daily_report",
            "mark",
            "work",
            "review",
            "context",
            "control",
            "outbox",
        ):
            connection.execute(text(f"DELETE FROM fao.grok_operator_{table}"))
        connection.execute(text("DELETE FROM fao.grok_operator_task"))
        connection.execute(text("DELETE FROM fao.grok_operator_command"))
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


def _task(connection, request_id):
    return OperatorPort().task(connection, str(EntityId.deterministic("operator_task", request_id)))


def _consumed_event(connection, available: datetime) -> None:
    connection.execute(
        text("""INSERT INTO fao.grok_simulation_market_event
            (snapshot_id,snapshot_sha256,observation_id,observation_sha256,instrument,event_time,
             available_time,processed_at,source_ref,status,reason)
            VALUES (:snapshot,:sha,:observation,:sha,'SHFE.AG2606',:time,:time,:time,
                'test:schedule-only','CONSUMED','QUALIFIED_EXECUTION_QUOTE')"""),
        {"snapshot": uuid4(), "observation": uuid4(), "sha": "b" * 64, "time": available},
    )


def _review(connection, fill_id, claim_request_id, now):
    port, worker = OperatorPort(), OperatorProcessor()
    episode = port.reviews(connection, fill_id)["result"]["reviews"][0]["episode"]
    port.submit(
        connection,
        "review.submit",
        f"review-{claim_request_id}",
        {
            "episode_id": episode["episode_id"],
            "fill_id": fill_id,
            "claim_request_id": claim_request_id,
            "judgment": {
                "process_quality": "UNKNOWN",
                "outcome_quality": "POOR",
                "execution_quality": "GOOD",
                "market_path_quality": "UNKNOWN",
                "findings": ["Isolated test episode closed at the owner stop"],
                "cause_hypotheses": [],
                "observation": "Cause unknown in an isolated test",
            },
        },
        now,
    )
    worker.process_pending(connection, now=now)
    assert _task(connection, f"review-{claim_request_id}")["status"] == "COMPLETED"


def test_reports_backfill_weekday_cutoffs_in_order_and_fold_closed_days(db):
    fill_id, _ = _closed_bot_episode(db)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert publish_daily_reports(connection, TUE_CUTOFF - timedelta(minutes=1)) == 0
        assert publish_daily_reports(connection, TUE_CUTOFF + timedelta(minutes=1)) == 1
        assert publish_daily_reports(connection, TUE_CUTOFF + timedelta(minutes=2)) == 0
        report = OperatorPort().daily_report(connection, trading_date="2026-08-25")["result"]
    assert report["frozen"] is True
    assert report["report_sha256"] == digest(report["report"])
    body = report["report"]
    # The Monday 22:00 CST night session belongs to Tuesday's trading date.
    assert body["window"]["end"] == "2026-08-25T07:30:00Z"
    assert body["day"]["fill_count"] == 2
    assert Decimal(body["day"]["realized_pnl"]) == Decimal("-45")
    assert Decimal(body["day"]["fees"]) == Decimal("2")
    assert Decimal(body["account"]["cash_at_cutoff"]) == Decimal("999953")
    assert body["account"]["reconciled_with_ledger"] is True
    assert body["open_positions"] == {"available": True, "reason": None, "lots": [], "unrealized_pnl": "0"}
    assert [fill["role"] for fill in body["fills"]] == ["ENTRY", "PROTECTIVE_EXIT"]
    assert body["closed_episode_fill_ids"] == [fill_id]
    assert body["decisions"]["TRADE"] == 1
    assert report["live_reviews"] == [{"fill_id": fill_id, "review_work_status": "PENDING", "reviewed": False}]
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        _consumed_event(connection, datetime(2026, 8, 27, 13, 30, tzinfo=UTC))  # Thu night -> Fri
        _consumed_event(connection, datetime(2026, 8, 28, 13, 30, tzinfo=UTC))  # Fri night -> Mon
        # Service offline over the weekend: Monday 16:00 CST backfills in date order.
        assert publish_daily_reports(connection, datetime(2026, 8, 31, 8, 0, tzinfo=UTC)) == 2
        rows = connection.execute(
            text("SELECT trading_date,window_start,window_end FROM fao.grok_operator_daily_report ORDER BY 1")
        ).all()
        work = connection.execute(
            text(
                "SELECT payload->>'trading_date',due_at FROM fao.grok_operator_work WHERE kind='DAILY_REPORT' ORDER BY 2"
            )
        ).all()
    assert [row[0].isoformat() for row in rows] == ["2026-08-25", "2026-08-28", "2026-08-31"]
    # Wednesday/Thursday had no qualified quotes and fold into Friday; Saturday folds into Monday.
    assert rows[1][1] == TUE_CUTOFF and rows[1][2] == datetime(2026, 8, 28, 7, 30, tzinfo=UTC)
    assert rows[2][1] == rows[1][2] and rows[2][2] == datetime(2026, 8, 31, 7, 30, tzinfo=UTC)
    assert [item[0] for item in work] == ["2026-08-25", "2026-08-28", "2026-08-31"]


def test_daily_backfill_batches_oldest_days_and_jumps_over_long_empty_gap(db):
    _closed_bot_episode(db)
    now = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        for offset in range(1, 46):
            instant = datetime(2026, 8, 24, 1, 0, tzinfo=UTC) + timedelta(days=offset)
            if instant.weekday() < 5:
                _consumed_event(connection, instant)
        _consumed_event(connection, datetime(2026, 11, 2, 1, 0, tzinfo=UTC))
        first = publish_daily_reports(connection, now)
        assert 0 < first <= 31
        first_dates = (
            connection.execute(text("SELECT trading_date FROM fao.grok_operator_daily_report ORDER BY trading_date"))
            .scalars()
            .all()
        )
        assert len(first_dates) == first
        assert first_dates[0].isoformat() == "2026-08-25"
        assert first_dates[-1].isoformat() < "2026-10-01"
        second = publish_daily_reports(connection, now)
        assert second > 0
        dates = (
            connection.execute(text("SELECT trading_date FROM fao.grok_operator_daily_report ORDER BY trading_date"))
            .scalars()
            .all()
        )
        assert dates[:first] == first_dates
        assert len(dates) == first + second
        assert dates[-1].isoformat() == "2026-10-08"
        assert publish_daily_reports(connection, now) == 1
        dates = (
            connection.execute(text("SELECT trading_date FROM fao.grok_operator_daily_report ORDER BY trading_date"))
            .scalars()
            .all()
        )
        assert dates[-1].isoformat() == "2026-11-02"
        assert publish_daily_reports(connection, now) == 0
        rows = connection.execute(
            text("SELECT window_start,window_end FROM fao.grok_operator_daily_report ORDER BY trading_date")
        ).all()
    assert all(rows[i][1] == rows[i + 1][0] for i in range(len(rows) - 1))


def test_backlog_claims_review_before_report_and_skips_stale_research(db):
    fill_id, _ = _closed_bot_episode(db)
    port, worker = OperatorPort(), OperatorProcessor()
    stale = _market(at(13), at(14))
    now = TUE_CUTOFF + timedelta(minutes=30)
    with db.begin() as connection:
        worker.publish_context(connection, stale, stale.as_of.value)
        publish_daily_reports(connection, TUE_CUTOFF + timedelta(minutes=1))
        fresh_key = "research-context:test-fresh"
        connection.execute(
            text("""INSERT INTO fao.grok_operator_work
                (work_id,dedupe_key,kind,status,payload,due_at,expires_at,created_at,updated_at)
                VALUES (:id,:key,'RESEARCH_CONTEXT','PENDING',CAST(:payload AS jsonb),:due,:expires,:due,:due)"""),
            {
                "id": EntityId.deterministic("agent_work_task", fresh_key).value,
                "key": fresh_key,
                "payload": json.dumps({"expires_at": (now + timedelta(seconds=20)).isoformat()}),
                "due": now - timedelta(seconds=5),
                "expires": now + timedelta(seconds=20),
            },
        )
        routine = port.routine(connection, now=now)["result"]
        assert routine["stale_research_to_skip"] == 1
        assert [item["kind"] for item in routine["queue"]] == ["TRADE_REVIEW", "RESEARCH_CONTEXT"]
        assert routine["daily_reports_waiting_for_reviews"] == 1
        port.submit(connection, "tasks.claim", "backlog-1", {}, now)
        worker.process_pending(connection, now=now)
        first = _task(connection, "backlog-1")["result"]
        assert first["work"]["kind"] == "TRADE_REVIEW"
        assert first["skipped_expired"] == 1
        port.submit(connection, "tasks.claim", "report-too-early", {"kind": "DAILY_REPORT"}, now)
        worker.process_pending(connection, now=now)
        early = _task(connection, "report-too-early")["result"]
        assert early["work"] is None and early["blocked_by"] == "EARLIER_TRADE_REVIEW"
        _review(connection, fill_id, "backlog-1", now)
        port.submit(connection, "tasks.claim", "backlog-2", {}, now)
        worker.process_pending(connection, now=now)
        second = _task(connection, "backlog-2")["result"]["work"]
        assert second["kind"] == "DAILY_REPORT"
        assert second["payload"]["trading_date"] == "2026-08-25"
        report = port.daily_report(connection, trading_date="2026-08-25")["result"]
        assert report["live_reviews"][0]["reviewed"] is True
        wrong = {"work_id": second["work_id"], "claim_request_id": "backlog-2", "outcome": {"report_sha256": "0" * 64}}
        port.submit(connection, "tasks.complete", "report-wrong", wrong, now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "report-wrong")["error_code"] == "REPORT_DIGEST_MISMATCH"
        right = dict(wrong, outcome={"report_sha256": report["report_sha256"], "summary": "loss of 47 incl fees"})
        port.submit(connection, "tasks.complete", "report-right", right, now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "report-right")["status"] == "COMPLETED"
        port.submit(connection, "tasks.claim", "backlog-3", {}, now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "backlog-3")["result"]["work"]["kind"] == "RESEARCH_CONTEXT"
        statuses = dict(
            connection.execute(text("SELECT kind||':'||status,count(*) FROM fao.grok_operator_work GROUP BY 1")).all()
        )
    assert statuses == {
        "TRADE_REVIEW:COMPLETED": 1,
        "DAILY_REPORT:COMPLETED": 1,
        "RESEARCH_CONTEXT:EXPIRED": 1,
        "RESEARCH_CONTEXT:CLAIMED": 1,
    }


def test_expired_review_lease_resurfaces_and_unready_review_does_not_hold_reports(db):
    _closed_bot_episode(db)
    port, worker = OperatorPort(), OperatorProcessor()
    now = TUE_CUTOFF + timedelta(minutes=30)
    with db.begin() as connection:
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_service (singleton,status,started_at,heartbeat_at,updated_at)
                VALUES (TRUE,'RECOVERING',:now,:now,:now)"""),
            {"now": now},
        )
        publish_daily_reports(connection, TUE_CUTOFF + timedelta(minutes=1))
        port.submit(connection, "tasks.claim", "lease-lost", {}, now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "lease-lost")["result"]["work"]["kind"] == "TRADE_REVIEW"
        later = now + timedelta(minutes=11)
        connection.execute(text("UPDATE fao.grok_simulation_service SET heartbeat_at=:now"), {"now": later})
        routine = port.routine(connection, now=later)["result"]
        assert routine["next_action"] == "CLAIM_TRADE_REVIEW"
        assert routine["daily_reports_waiting_for_reviews"] == 1
        # A review whose episode can never become ready (partial exit / missing facts) must not block reports.
        connection.execute(
            text("""UPDATE fao.grok_operator_work SET payload=payload||jsonb_build_object('episode_ready',false)
                WHERE kind='TRADE_REVIEW'""")
        )
        routine = port.routine(connection, now=later)["result"]
        assert routine["daily_reports_waiting_for_reviews"] == 0
        assert [item["kind"] for item in routine["queue"]] == ["TRADE_REVIEW", "DAILY_REPORT"]
        port.submit(connection, "tasks.claim", "unready-review", {}, later)
        worker.process_pending(connection, now=later)
        review_work = _task(connection, "unready-review")["result"]["work"]
        assert review_work["payload"]["episode_ready"] is False
        port.submit(
            connection,
            "tasks.fail",
            "unready-review-fail",
            {
                "work_id": review_work["work_id"],
                "claim_request_id": "unready-review",
                "outcome": {"summary": "episode not ready", "missing": review_work["payload"]["missing"]},
            },
            later,
        )
        port.submit(connection, "tasks.claim", "report-after-fail", {"kind": "DAILY_REPORT"}, later)
        worker.process_pending(connection, now=later)
        assert _task(connection, "unready-review-fail")["status"] == "COMPLETED"
        report_work = _task(connection, "report-after-fail")["result"]["work"]
        stored = port.daily_report(connection, trading_date="2026-08-25")["result"]["report_sha256"]
        blank = {"work_id": report_work["work_id"], "claim_request_id": "report-after-fail"}
        port.submit(
            connection, "tasks.complete", "report-no-summary", dict(blank, outcome={"report_sha256": stored}), later
        )
        port.submit(connection, "pause", "pause-routine", {}, later)
        worker.process_pending(connection, now=later)
        assert _task(connection, "report-no-summary")["error_code"] == "INVALID_INPUT"
        assert _task(connection, "pause-routine")["status"] == "COMPLETED"
        fresh_key = "research-context:paused"
        connection.execute(
            text("""INSERT INTO fao.grok_operator_work
                (work_id,dedupe_key,kind,status,payload,due_at,expires_at,created_at,updated_at)
                VALUES (:id,:key,'RESEARCH_CONTEXT','PENDING',CAST(:payload AS jsonb),:now,:expires,:now,:now)"""),
            {
                "id": EntityId.deterministic("agent_work_task", fresh_key).value,
                "key": fresh_key,
                "payload": json.dumps({"expires_at": (later + timedelta(seconds=20)).isoformat()}),
                "now": later,
                "expires": later + timedelta(seconds=20),
            },
        )
        paused = routine_projection(connection, later, context_eligible=True)
    assert paused["queue"][0]["kind"] == "RESEARCH_CONTEXT"
    assert paused["next_action"] == "IDLE"


def test_weekly_comparison_freezes_saturday_waits_for_review_and_backfills_contiguously(db):
    fill_id, _ = _closed_bot_episode(db)
    port, worker = OperatorPort(), OperatorProcessor()
    saturday = datetime(2026, 8, 29, 2, 0, tzinfo=UTC)  # 10:00 Asia/Shanghai
    experiment_sha = "c" * 64
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("""INSERT INTO fao.grok_learning_experiment
                (content_sha256,research_episode_id,instrument,dataset_manifest_sha256,source_code_ref,
                 verdict,payload,recorded_at)
                VALUES (:sha,'research-episode:test','SHFE.AG.DOMINANT_OI',:sha,'source-sha256:test','REJECT',
                    CAST(:payload AS jsonb),:at)"""),
            {
                "sha": experiment_sha,
                "at": datetime(2026, 8, 26, 3, 0, tzinfo=UTC),
                "payload": json.dumps(
                    {
                        "mode": "RETROSPECTIVE_SEALED_REPLAY",
                        "plan": {"primary_metric": "accuracy", "control": "inverted signal direction"},
                        "result": {
                            "tool_runs": [
                                {
                                    "tool": "l0_signal_test",
                                    "status": "SUCCESS",
                                    "metrics": [["signal_accuracy", "0.44"]],
                                }
                            ]
                        },
                    }
                ),
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_learning_strategy_baseline
                (strategy_ref,experiment_sha256,hypothesis_ref,plan_ref,instrument,dataset_manifest_sha256,
                 source_code_ref,registered_at)
                VALUES (:ref,:sha,'hypothesis://test','experiment-plan://test','SHFE.AG.DOMINANT_OI',:sha,
                    'source-sha256:test',:at)"""),
            {
                "ref": "strategy-version://" + "d" * 64,
                "sha": experiment_sha,
                "at": datetime(2026, 8, 26, 3, 1, tzinfo=UTC),
            },
        )
        assert publish_weekly_reports(connection, saturday - timedelta(minutes=1)) == 0
        assert publish_weekly_reports(connection, saturday) == 1
        assert publish_weekly_reports(connection, saturday + timedelta(minutes=5)) == 0
        stored = port.weekly_report(connection)["result"]
    assert stored["week_ending"] == "2026-08-29" and stored["report_sha256"] == digest(stored["report"])
    body = stored["report"]
    assert body["window"]["end"] == "2026-08-29T02:00:00Z"
    assert body["simulation"]["week"]["fill_count"] == 2
    assert Decimal(body["simulation"]["week"]["realized_pnl"]) == Decimal("-45")
    assert body["simulation"]["proposal_strategy_attribution"] == [
        {
            "strategy_version": "grok-bot-discretionary-v1",
            "research_baseline_ref": None,
            "proposal_direction": "LONG",
            "decision_count": 1,
        }
    ]
    assert body["simulation"]["historical_unattributed_decisions"] == 0
    assert body["simulation"]["research_baseline_attribution"] == "OPTIONAL_REFERENCE_ONLY_NO_ACTIVATION_AUTHORITY"
    assert [episode["reviewed"] for episode in body["episodes"]] == [False]
    assert body["episodes"][0]["strategy_version"] == "grok-bot-discretionary-v1"
    assert body["episodes"][0]["research_baseline_ref"] is None
    (experiment,) = body["experiments"]
    assert experiment["verdict"] == "REJECT" and experiment["primary_metric"] == "accuracy"
    assert experiment["registered_baseline_ref"] == "strategy-version://" + "d" * 64
    assert experiment["tool_runs"] == [
        {"tool": "l0_signal_test", "status": "SUCCESS", "metrics": [["signal_accuracy", "0.44"]]}
    ]
    assert [row["experiment_verdict"] for row in body["baselines"]] == ["REJECT"]
    assert body["activation_allowed"] is False and body["execution_authority"] is False

    now = saturday + timedelta(minutes=10)
    with db.begin() as connection:
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_service (singleton,status,started_at,heartbeat_at,updated_at)
                VALUES (TRUE,'RECOVERING',:now,:now,:now)"""),
            {"now": now},
        )
        routine = port.routine(connection, now=now)["result"]
        assert [item["kind"] for item in routine["queue"]] == ["TRADE_REVIEW"]
        assert routine["daily_reports_waiting_for_reviews"] == 1
        assert routine["state"]["latest_weekly_report"] == "2026-08-29"
        port.submit(connection, "tasks.claim", "week-too-early", {"kind": "STRATEGY_COMPARISON"}, now)
        port.submit(connection, "tasks.claim", "week-review", {}, now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "week-too-early")["result"]["blocked_by"] == "EARLIER_TRADE_REVIEW"
        _review(connection, fill_id, "week-review", now)
        assert port.routine(connection, now=now)["result"]["next_action"] == "CLAIM_STRATEGY_COMPARISON"
        port.submit(connection, "tasks.claim", "week-claim", {}, now)
        worker.process_pending(connection, now=now)
        work = _task(connection, "week-claim")["result"]["work"]
        assert work["kind"] == "STRATEGY_COMPARISON" and work["payload"]["report_sha256"] == stored["report_sha256"]
        ack = {"work_id": work["work_id"], "claim_request_id": "week-claim"}
        port.submit(connection, "tasks.complete", "week-wrong", dict(ack, outcome={"report_sha256": "0" * 64}), now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "week-wrong")["error_code"] == "REPORT_DIGEST_MISMATCH"
        outcome = {"report_sha256": stored["report_sha256"], "summary": "One losing AG trade; baseline REJECT"}
        port.submit(connection, "tasks.complete", "week-ack", dict(ack, outcome=outcome), now)
        worker.process_pending(connection, now=now)
        assert _task(connection, "week-ack")["status"] == "COMPLETED"
        assert port.weekly_report(connection, week_ending="2026-08-29")["result"]["comparison_work"]["status"] == (
            "COMPLETED"
        )
        # Service down for three weeks: one pass freezes each missed Saturday with contiguous windows.
        assert publish_weekly_reports(connection, datetime(2026, 9, 19, 2, 1, tzinfo=UTC)) == 3
        rows = connection.execute(
            text("SELECT week_ending,window_start,window_end FROM fao.grok_operator_weekly_report ORDER BY 1")
        ).all()
        with pytest.raises(OperatorError) as weekday:
            port.weekly_report(connection, week_ending="2026-08-28")
        assert weekday.value.code == "INVALID_WEEK_ENDING"
        with pytest.raises(OperatorError) as missing:
            port.weekly_report(connection, week_ending="2026-09-26")
    assert missing.value.code == "REPORT_NOT_GENERATED"
    assert [row[0].isoformat() for row in rows] == ["2026-08-29", "2026-09-05", "2026-09-12", "2026-09-19"]
    assert all(rows[i][2] == rows[i + 1][1] for i in range(3))


def test_weekly_backfill_batches_all_missed_saturdays_after_long_outage(db):
    _closed_bot_episode(db)
    now = datetime(2026, 11, 28, 2, 1, tzinfo=UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert publish_weekly_reports(connection, now) == 8
        first = connection.execute(
            text("SELECT week_ending,window_start,window_end FROM fao.grok_operator_weekly_report ORDER BY week_ending")
        ).all()
        assert first[0][0].isoformat() == "2026-08-29"
        assert first[-1][0].isoformat() == "2026-10-17"
        assert publish_weekly_reports(connection, now) == 6
        rows = connection.execute(
            text("SELECT week_ending,window_start,window_end FROM fao.grok_operator_weekly_report ORDER BY week_ending")
        ).all()
        assert publish_weekly_reports(connection, now) == 0
        work_count = connection.execute(
            text("SELECT count(*) FROM fao.grok_operator_work WHERE kind='STRATEGY_COMPARISON'")
        ).scalar_one()
    assert len(rows) == work_count == 14
    assert rows[-1][0].isoformat() == "2026-11-28"
    assert all(rows[i][0] + timedelta(days=7) == rows[i + 1][0] for i in range(13))
    assert all(rows[i][2] == rows[i + 1][1] for i in range(13))


def test_weekly_report_discloses_truncation_and_counts_all_review_quality(db):
    fill_id, _ = _closed_bot_episode(db)
    port, worker = OperatorPort(), OperatorProcessor()
    now = datetime(2026, 8, 25, 8, 0, tzinfo=UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        port.submit(connection, "tasks.claim", "quality-claim", {"kind": "TRADE_REVIEW"}, now)
        worker.process_pending(connection, now=now)
        _review(connection, fill_id, "quality-claim", now)
        for index in range(100):
            key = f"review:overflow-{index}"
            connection.execute(
                text("""INSERT INTO fao.grok_operator_work
                    (work_id,dedupe_key,kind,status,payload,due_at,created_at,updated_at)
                    VALUES (:id,:key,'TRADE_REVIEW','PENDING',CAST(:payload AS jsonb),:due,:due,:due)"""),
                {
                    "id": EntityId.deterministic("agent_work_task", key).value,
                    "key": key,
                    "payload": json.dumps({"fill_id": str(EntityId.new("fill"))}),
                    "due": datetime(2026, 8, 24, 14, 0, 5, tzinfo=UTC) + timedelta(microseconds=index),
                },
            )
        for index in range(101):
            connection.execute(
                text("""INSERT INTO fao.grok_learning_experiment
                    (content_sha256,research_episode_id,instrument,dataset_manifest_sha256,source_code_ref,
                     verdict,payload,recorded_at)
                    VALUES (:sha,:episode,'SHFE.AG.DOMINANT_OI',:sha,'source-sha256:test','REJECT',
                        '{}'::jsonb,:at)"""),
                {
                    "sha": f"{index:064x}",
                    "episode": f"research-episode:overflow-{index}",
                    "at": datetime(2026, 8, 26, 3, 0, tzinfo=UTC) + timedelta(microseconds=index),
                },
            )
        assert publish_weekly_reports(connection, datetime(2026, 8, 29, 2, 0, tzinfo=UTC)) == 1
        result = port.weekly_report(connection)["result"]
    report = result["report"]
    assert report["sections"]["episodes"] == {"total": 101, "displayed": 100, "truncated": True}
    assert report["sections"]["experiments"] == {"total": 101, "displayed": 100, "truncated": True}
    assert report["sections"]["validations"] == {"total": 0, "displayed": 0, "truncated": False}
    assert all(episode["reviewed"] is False for episode in report["episodes"])
    assert report["review_quality_at_freeze"]["outcome_quality"] == {"POOR": 1}
    assert result["live_review_quality"]["outcome_quality"] == {"POOR": 1}


def test_report_separates_unrealized_mark_and_hides_positions_after_later_fills(db):
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
    )
    simulation, worker = PersistentSimulation(), OperatorProcessor()
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=strong,
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        simulation.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        order = simulation.accept_proposal(
            connection,
            request_key="open-only",
            proposal=_proposal(strong),
            snapshot=strong,
            constitution=constitution,
            now=strong.as_of,
        )
        assert order is not None
        assert len(simulation.consume_snapshot(connection, opening, opening.as_of)) == 1
        worker.publish_context(connection, opening, opening.as_of.value)
        report = build_daily_report(
            connection,
            trading_date=None,
            window_start=strong.as_of.value - timedelta(minutes=1),
            window_end=TUE_CUTOFF,
            generated_at=TUE_CUTOFF,
        )
        before_fill = build_daily_report(
            connection,
            trading_date=None,
            window_start=strong.as_of.value - timedelta(minutes=1),
            window_end=opening.as_of.value - timedelta(seconds=1),
            generated_at=TUE_CUTOFF,
        )
    positions = report["open_positions"]
    assert positions["available"] is True
    (lot,) = positions["lots"]
    assert lot["direction"] == "LONG" and Decimal(lot["average_price"]) == Decimal("6001")
    assert lot["mark"]["basis"] == "EXIT_SIDE_QUOTE" and Decimal(lot["mark"]["bid_price"]) == Decimal("5999")
    assert lot["mark"]["age_seconds_at_cutoff"] == int((TUE_CUTOFF - opening.as_of.value).total_seconds())
    assert Decimal(lot["unrealized_pnl"]) == Decimal("-30")
    assert Decimal(positions["unrealized_pnl"]) == Decimal("-30")
    assert Decimal(report["day"]["realized_pnl"]) == Decimal("0")
    assert Decimal(report["account"]["cash_at_cutoff"]) == Decimal("999999")
    assert before_fill["open_positions"]["available"] is False
    assert before_fill["open_positions"]["reason"] == "FILLS_AFTER_CUTOFF"
    assert Decimal(before_fill["account"]["cash_at_cutoff"]) == Decimal("1000000")


def test_routine_checkin_records_cadence_and_notifies_only_on_change(db, tmp_path, capsys):
    port, worker = OperatorPort(), OperatorProcessor()
    start = datetime(2026, 9, 28, 1, 0, tzinfo=UTC)
    with db.begin() as connection:
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_service (singleton,status,started_at,heartbeat_at,updated_at)
                VALUES (TRUE,'RUNNING',:now,:now,:now)"""),
            {"now": start},
        )
        first = port.routine(connection, now=start)["result"]
        assert first["next_action"] == "IDLE"
        assert first["notify_recommended"] is True
        assert first["cadence"]["field_verified"] is False
        port.submit(
            connection, "routine.checkin", "routine-1", {"state_digest": first["state_digest"], "notified": True}, start
        )
        worker.process_pending(connection, now=start)
        later = start + timedelta(seconds=300)
        connection.execute(text("UPDATE fao.grok_simulation_service SET heartbeat_at=:now"), {"now": later})
        same = port.routine(connection, now=later)["result"]
        assert same["state_digest"] == first["state_digest"]
        assert same["notify_recommended"] is False
        port.submit(
            connection, "routine.checkin", "routine-2", {"state_digest": same["state_digest"], "notified": False}, later
        )
        worker.process_pending(connection, now=later)
        assert _task(connection, "routine-2")["result"]["interval_seconds"] == 300
        port.submit(connection, "pause", "pause-routine", {}, later)
        worker.process_pending(connection, now=later)
        changed = port.routine(connection, now=later)["result"]
        assert changed["notify_recommended"] is True and changed["paused"] is True
        assert changed["cadence"]["observed_checkins"] == 2
        assert changed["cadence"]["median_interval_seconds"] == 300
        stale = port.routine(connection, now=later + timedelta(minutes=5))["result"]
        assert stale["next_action"] == "SERVICE_ATTENTION"
        with pytest.raises(OperatorError) as error:
            port.submit(connection, "routine.checkin", "routine-bad", {"state_digest": "x", "notified": True})
        assert error.value.code == "INVALID_INPUT"
    assert main(["operator", "--database-url", DATABASE_URL, "routine", "next"]) == 0
    response = json.loads(capsys.readouterr().out)
    assert response["protocol_version"] == "grok-operator-v1"
    assert response["result"]["execution_authority"] is False


class _FakeLaunchctl:
    def __init__(self, running: bool) -> None:
        self.running = running
        self.loaded = True
        self.fail_bootout = False
        self.unknown_before_bootout = False
        self.unknown_after_bootout = False
        self.on_print = None
        self.on_bootout = None
        self.calls: list[list[str]] = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[1] == "print":
            if self.on_print is not None:
                self.on_print()
            if self.unknown_before_bootout and self.loaded:
                return subprocess.CompletedProcess(argv, 5, "", "query failed")
            if self.unknown_after_bootout and not self.loaded:
                return subprocess.CompletedProcess(argv, 5, "", "query failed")
            if not self.loaded:
                return subprocess.CompletedProcess(argv, 113, "", "not loaded")
            body = (
                "\tstate = running\n\tpid = 4242\n\t\tstate = active\n" if self.running else "\tstate = not running\n"
            )
            return subprocess.CompletedProcess(argv, 0, body, "")
        if argv[1] == "bootout":
            if self.on_bootout is not None:
                self.on_bootout()
            if self.fail_bootout:
                return subprocess.CompletedProcess(argv, 1, "", "failed")
            self.loaded = self.running = False
        if argv[1] in ("bootstrap", "kickstart"):
            self.loaded = self.running = True
        return subprocess.CompletedProcess(argv, 0, "", "")


def _plist(tmp_path, url):
    path = tmp_path / "service.plist"
    path.write_bytes(
        plistlib.dumps(
            {"Label": "com.qiu.futures-agent-os.simulation", "EnvironmentVariables": {"FAO_DATABASE_URL": url}}
        )
    )
    return path


def _service(args, capsys):
    code = main(["operator", "--database-url", DATABASE_URL, "service", *args])
    return code, json.loads(capsys.readouterr().out)


def test_service_control_refuses_foreign_database_and_unsafe_actions(db, tmp_path, capsys, monkeypatch):
    fake = _FakeLaunchctl(running=True)
    foreign = LaunchdServiceControl(
        plist=_plist(tmp_path, "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp"), runner=fake, uid=501
    )
    monkeypatch.setattr(cli, "_service_control", lambda: foreign)
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["error_code"] == "SERVICE_DATABASE_MISMATCH"
    code, response = _service(["status"], capsys)
    assert code == 0 and response["result"]["bound_to_this_database"] is False
    assert not any(call[1] in ("bootout", "kickstart", "bootstrap") for call in fake.calls)

    bound = LaunchdServiceControl(plist=_plist(tmp_path, DATABASE_URL), runner=fake, uid=501)
    monkeypatch.setattr(cli, "_service_control", lambda: bound)
    now = datetime.now(UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), RecordedAt.from_datetime(now))
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_service
                (singleton,status,started_at,heartbeat_at,last_quote_at,updated_at)
                VALUES (TRUE,'RECOVERING',:now,:now,:old,:now)"""),
            {"now": now, "old": now - timedelta(days=1)},
        )
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["error_code"] == "SERVICE_STOP_UNSAFE"
    assert response["result"]["guard"]["blocking"] == ["PAUSE_REQUIRED"]
    code, response = _service(["restart"], capsys)
    assert code == 1 and response["error_code"] == "SERVICE_RESTART_UNSAFE"
    assert response["result"]["guard"]["blocking"] == ["SERVICE_NOT_RUNNING_ON_LIVE_QUOTES", "NO_FRESH_QUALIFIED_QUOTE"]
    assert not any(call[1] in ("bootout", "kickstart", "bootstrap") for call in fake.calls)

    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("UPDATE fao.grok_simulation_service SET status='RUNNING',last_quote_at=:now"), {"now": now}
        )
        OperatorPort().submit(connection, "pause", "pause-before-stop", {}, now)
        OperatorProcessor().process_pending(connection, now=now)
    code, response = _service(["restart"], capsys)
    assert code == 0 and ["launchctl", "kickstart", "-k", "gui/501/com.qiu.futures-agent-os.simulation"] in fake.calls
    fake.running = False
    code, response = _service(["stop"], capsys)
    assert code == 0 and ["launchctl", "bootout", "gui/501/com.qiu.futures-agent-os.simulation"] in fake.calls
    assert response["result"]["guard"]["facts"]["paused"] is True


def test_stop_fence_blocks_resume_and_open_until_verified_start(db, tmp_path, capsys, monkeypatch):
    now = datetime.now(UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), RecordedAt.from_datetime(now))
        OperatorPort().submit(connection, "pause", "pause-stop-race", {}, now)
        OperatorProcessor().process_pending(connection, now=now)

    fake = _FakeLaunchctl(running=True)
    monkeypatch.setattr(
        cli,
        "_service_control",
        lambda: LaunchdServiceControl(plist=_plist(tmp_path, DATABASE_URL), runner=fake, uid=501),
    )
    observed = []

    def acknowledge():
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            token = connection.execute(
                text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton")
            ).scalar_one()
            if token is not None:
                SimulationRuntime(db, lambda: (), operator=OperatorProcessor())._process_operator_in_transaction(
                    connection, now
                )

    def attempt_new_risk():
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            row = connection.execute(
                text("SELECT stop_token,stop_ack_token FROM fao.grok_operator_control WHERE singleton")
            ).one()
            assert row.stop_token is not None and row.stop_ack_token == row.stop_token
            port = OperatorPort()
            port.submit(connection, "resume", "resume-during-stop", {}, now)
            OperatorProcessor().process_pending(connection, now=now)
            assert _task(connection, "resume-during-stop")["error_code"] == "SERVICE_STOP_IN_PROGRESS"
            with pytest.raises(OperatorError) as error:
                OperatorProcessor()._execute(connection, "proposal.submit", {"action": "OPEN"}, "open-during-stop", now)
            assert error.value.code == "SIMULATION_PAUSED"
            observed.append(row.stop_token)

    fake.on_print = acknowledge
    fake.on_bootout = attempt_new_risk
    code, response = _service(["stop"], capsys)
    assert code == 0 and observed and response["result"]["guard"]["facts"]["stop_acknowledged"]
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() == observed[0]
    code, response = _service(["stop"], capsys)
    assert code == 0 and response["result"]["launchd"]["after"]["loaded"] is False
    code, response = _service(["start"], capsys)
    assert code == 0 and response["result"]["launchd"]["after"]["running"] is True
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() is None
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        OperatorPort().submit(connection, "resume", "resume-after-start", {}, now)
        OperatorProcessor().process_pending(connection, now=now)
        assert _task(connection, "resume-after-start")["status"] == "COMPLETED"


def test_failed_bootout_retains_fence_and_retry_can_finish(db, tmp_path, capsys, monkeypatch):
    now = datetime.now(UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), RecordedAt.from_datetime(now))
        OperatorPort().submit(connection, "pause", "pause-failed-bootout", {}, now)
        OperatorProcessor().process_pending(connection, now=now)
    fake = _FakeLaunchctl(running=True)
    fake.fail_bootout = True
    fake.on_print = lambda: _ack_stop_for_test(db, now)
    monkeypatch.setattr(
        cli,
        "_service_control",
        lambda: LaunchdServiceControl(plist=_plist(tmp_path, DATABASE_URL), runner=fake, uid=501),
    )
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["error_code"] == "SERVICE_CONTROL_FAILED"
    with db.connect() as connection:
        token = connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one()
        assert token is not None
    code, response = _service(["restart"], capsys)
    assert code == 1 and "SERVICE_STOP_IN_PROGRESS" in response["result"]["guard"]["blocking"]
    fake.fail_bootout = False
    code, response = _service(["stop"], capsys)
    assert code == 0
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() == token


def test_unknown_launchctl_result_is_not_treated_as_stopped(db, tmp_path, capsys, monkeypatch):
    now = datetime.now(UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), RecordedAt.from_datetime(now))
        OperatorPort().submit(connection, "pause", "pause-unknown-launchctl", {}, now)
        OperatorProcessor().process_pending(connection, now=now)
    fake = _FakeLaunchctl(running=True)
    fake.on_print = lambda: _ack_stop_for_test(db, now)
    fake.unknown_after_bootout = True
    monkeypatch.setattr(
        cli,
        "_service_control",
        lambda: LaunchdServiceControl(plist=_plist(tmp_path, DATABASE_URL), runner=fake, uid=501),
    )
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["error_code"] == "SERVICE_STOP_UNVERIFIED"
    assert any(call[1] == "bootout" for call in fake.calls)
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() is not None


def test_unknown_state_before_bootout_keeps_stop_fence(db, tmp_path, capsys, monkeypatch):
    now = datetime.now(UTC)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), RecordedAt.from_datetime(now))
        OperatorPort().submit(connection, "pause", "pause-unknown-before", {}, now)
        OperatorProcessor().process_pending(connection, now=now)
    fake = _FakeLaunchctl(running=True)
    fake.unknown_before_bootout = True
    monkeypatch.setattr(
        cli,
        "_service_control",
        lambda: LaunchdServiceControl(plist=_plist(tmp_path, DATABASE_URL), runner=fake, uid=501),
    )
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["error_code"] == "SERVICE_STOP_UNVERIFIED"
    assert not any(call[1] == "bootout" for call in fake.calls)
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() is not None


def test_stop_never_fences_or_bootouts_with_order_or_position(db, tmp_path, capsys, monkeypatch):
    strong = _market(at(13), at(14))
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=strong,
    )
    simulation = PersistentSimulation()
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        simulation.initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        assert (
            simulation.accept_proposal(
                connection,
                request_key="stop-guard-order",
                proposal=_proposal(strong),
                snapshot=strong,
                constitution=constitution,
                now=strong.as_of,
            )
            is not None
        )
        OperatorPort().submit(connection, "pause", "pause-with-order", {}, strong.as_of.value)
        OperatorProcessor().process_pending(connection, now=strong.as_of.value)
    fake = _FakeLaunchctl(running=False)
    monkeypatch.setattr(
        cli,
        "_service_control",
        lambda: LaunchdServiceControl(plist=_plist(tmp_path, DATABASE_URL), runner=fake, uid=501),
    )
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["result"]["guard"]["blocking"] == ["WORKING_ORDERS"]
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        # A paused simulation cannot fill an opening order. Resume for the
        # fill, then check the stop guard with the resulting position paused.
        OperatorPort().submit(connection, "resume", "resume-for-fill", {}, strong.as_of.value)
        OperatorProcessor().process_pending(connection, now=strong.as_of.value)
        assert _task(connection, "resume-for-fill")["status"] == "COMPLETED"
        assert len(simulation.consume_snapshot(connection, opening, opening.as_of)) == 1
        OperatorPort().submit(connection, "pause", "pause-with-position", {}, opening.as_of.value)
        OperatorProcessor().process_pending(connection, now=opening.as_of.value)
        assert _task(connection, "pause-with-position")["status"] == "COMPLETED"
    code, response = _service(["stop"], capsys)
    assert code == 1 and response["result"]["guard"]["blocking"] == ["OPEN_POSITIONS_NEED_PROTECTION"]
    assert not any(call[1] == "bootout" for call in fake.calls)
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() is None


def test_stop_guard_waits_for_inflight_risk_transaction_then_sees_order(db):
    strong = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        PersistentSimulation().initialize(connection, EntityId.new("simulation_account"), strong.as_of)
        OperatorPort().submit(connection, "resume", "resume-before-inflight-risk", {}, strong.as_of.value)
        OperatorProcessor().process_pending(connection, now=strong.as_of.value)
    started = Event()

    def competing_stop():
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_runtime"))
            started.set()
            return request_stop(connection)

    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.begin() as connection:
            connection.execute(text("SET LOCAL ROLE fao_business_owner"))
            connection.execute(text("SELECT stop_token FROM fao.grok_operator_control WHERE singleton FOR UPDATE"))
            future = pool.submit(competing_stop)
            assert started.wait(5)
            with pytest.raises(FutureTimeoutError):
                future.result(timeout=0.2)
            assert (
                PersistentSimulation().accept_proposal(
                    connection,
                    request_key="inflight-before-stop",
                    proposal=_proposal(strong),
                    snapshot=strong,
                    constitution=constitution,
                    now=strong.as_of,
                )
                is not None
            )
            # Commit the order and pause atomically before releasing the guard lock.
            OperatorPort().submit(connection, "pause", "pause-inflight-risk", {}, strong.as_of.value)
            OperatorProcessor().process_pending(connection, now=strong.as_of.value)
            assert _task(connection, "pause-inflight-risk")["status"] == "COMPLETED"
        guard, token = future.result(timeout=5)
    assert token is None and guard["blocking"] == ["WORKING_ORDERS"]
    with db.connect() as connection:
        assert connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() is None


def _ack_stop_for_test(db, now):
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        if connection.execute(text("SELECT stop_token FROM fao.grok_operator_control")).scalar_one() is not None:
            SimulationRuntime(db, lambda: (), operator=OperatorProcessor())._process_operator_in_transaction(
                connection, now
            )
