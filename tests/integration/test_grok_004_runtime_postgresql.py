"""The service, rather than the CLI, executes queued operator intents."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_simulation_runtime import SimulationRuntime
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from test_grok_002_simulation_postgresql import _market, _proposal, at

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL")


def test_service_bootstraps_explicit_inbox_init_and_publishes_real_typed_context():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    market = _market(at(13), at(14))
    try:
        with engine.begin() as connection:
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
            queued = OperatorPort().submit(connection, "account.init", "service-init-1", {}, market.as_of.value)
            assert queued["status"] == "PENDING"
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_account")).scalar_one() == 0
        operator = OperatorProcessor()
        runtime = SimulationRuntime(engine, lambda: (market,), clock=lambda: market.as_of.value, operator=operator)
        operator.snapshot_provider = runtime.current_snapshot
        recovered = runtime.run(max_cycles=2)
        assert recovered.account.cash == recovered.account.initial_cash
        assert runtime.snapshot_for_id(str(market.snapshot_id)) is market
        with engine.connect() as connection:
            task = OperatorPort().task(connection, queued["result"]["task_id"])
            context = OperatorPort().context(connection)["result"]
            assert task["status"] == "COMPLETED"
            assert context["snapshot_id"] == str(market.snapshot_id)
            assert context["execution_authority"] is False
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 1
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_account")).scalar_one() == 1
    finally:
        engine.dispose()


def test_pending_pause_cancels_opening_order_before_snapshot_consumption():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    approved = _market(at(13), at(14))
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=approved,
    )
    simulation = PersistentSimulation()
    try:
        with engine.begin() as connection:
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
            simulation.initialize(connection, EntityId.new("simulation_account"), approved.as_of)
            simulation.accept_proposal(
                connection,
                request_key="pending-pause-opening",
                proposal=_proposal(approved),
                snapshot=approved,
                constitution=RiskConstitution(
                    "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
                ),
                now=approved.as_of,
            )

        def capture():
            with engine.begin() as connection:
                OperatorPort().submit(connection, "pause", "pause-before-opening-fill", {}, opening.as_of.value)
            return (opening,)

        runtime = SimulationRuntime(engine, capture, clock=lambda: opening.as_of.value, operator=OperatorProcessor())
        original_consume = runtime.simulation.consume_snapshot

        def checked_consume(connection, snapshot, now):
            assert OperatorProcessor.paused(connection)
            assert connection.execute(text("SELECT status FROM fao.grok_simulation_order")).scalar_one() == "CANCELLED"
            return original_consume(connection, snapshot, now)

        runtime.simulation.consume_snapshot = checked_consume
        runtime.run(max_cycles=1)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT status FROM fao.grok_operator_command")).scalar_one() == "COMPLETED"
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 1
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
    finally:
        engine.dispose()


def test_pending_pause_keeps_existing_position_protection_active():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    approved = _market(at(13), at(14))
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=approved,
    )
    exiting = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC)),
        bid="5998.0",
        ask="6000.0",
        same_rule_as=approved,
    )
    simulation = PersistentSimulation()
    try:
        with engine.begin() as connection:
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
            simulation.initialize(connection, EntityId.new("simulation_account"), approved.as_of)
            simulation.accept_proposal(
                connection,
                request_key="pause-protected-position",
                proposal=_proposal(approved),
                snapshot=approved,
                constitution=RiskConstitution(
                    "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
                ),
                now=approved.as_of,
            )
        with engine.begin() as connection:
            assert len(simulation.consume_snapshot(connection, opening, opening.as_of)) == 1
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 1

        def capture():
            with engine.begin() as connection:
                OperatorPort().submit(connection, "pause", "pause-before-protective-exit", {}, exiting.as_of.value)
            return (exiting,)

        SimulationRuntime(engine, capture, clock=lambda: exiting.as_of.value, operator=OperatorProcessor()).run(
            max_cycles=1
        )
        with engine.connect() as connection:
            assert OperatorProcessor.paused(connection)
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one() == 0
    finally:
        engine.dispose()


def test_proposal_is_processed_during_next_capture_against_its_snapshot_id():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    first = _market(at(13), at(14))
    next_event = RecordedAt(first.as_of.value.replace(second=15))
    next_time = RecordedAt(first.as_of.value.replace(second=16))
    second = _market(next_event, next_time, same_rule_as=first)
    try:
        with engine.begin() as connection:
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
            OperatorPort().submit(connection, "account.init", "poll-init-1", {}, first.as_of.value)
        current = [first.as_of.value]
        cycles = 0
        runtime: SimulationRuntime

        def capture():
            nonlocal cycles
            cycles += 1
            if cycles == 1:
                return (first,)
            current[0] = first.as_of.value.replace(second=10)
            with engine.begin() as connection:
                OperatorPort().submit(
                    connection,
                    "proposal.submit",
                    "during-next-capture-1",
                    {
                        "snapshot_id": str(first.snapshot_id),
                        "snapshot_sha256": first.expected_content_sha256,
                        "action": "NO_TRADE",
                        "reason": "No robust edge after review",
                    },
                    current[0],
                )
            runtime.poll_operator_commands()
            with engine.connect() as connection:
                assert (
                    connection.execute(
                        text("SELECT status FROM fao.grok_operator_command WHERE request_id='during-next-capture-1'")
                    ).scalar_one()
                    == "COMPLETED"
                )
            current[0] = next_time.value
            return (second,)

        operator = OperatorProcessor(
            constitution=RiskConstitution(
                "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
            )
        )
        runtime = SimulationRuntime(engine, capture, clock=lambda: current[0], operator=operator)
        operator.snapshot_provider = runtime.current_snapshot
        operator.snapshot_resolver = runtime.snapshot_for_id
        runtime.run(max_cycles=2)
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT count(*) FROM fao.grok_simulation_decision WHERE request_key='during-next-capture-1'")
                ).scalar_one()
                == 1
            )
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    finally:
        engine.dispose()


def test_out_of_order_quote_never_becomes_operator_context_or_proposal_basis():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    event = RecordedAt(datetime(2026, 8, 24, 14, 1, 1, tzinfo=UTC))
    first_time = RecordedAt(datetime(2026, 8, 24, 14, 1, 2, tzinfo=UTC))
    drift_time = RecordedAt(datetime(2026, 8, 24, 14, 1, 3, tzinfo=UTC))
    first = _market(event, first_time)
    drift = _market(event, drift_time, bid="5998.0", ask="6000.0", same_rule_as=first)
    try:
        with engine.begin() as connection:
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
            OperatorPort().submit(connection, "account.init", "ordered-init-1", {}, first_time.value)
        current = [first_time.value]
        samples = iter((first, drift))

        def capture():
            sample = next(samples)
            current[0] = sample.as_of.value
            return (sample,)

        operator = OperatorProcessor()
        runtime = SimulationRuntime(engine, capture, clock=lambda: current[0], operator=operator)
        operator.snapshot_provider = runtime.current_snapshot
        runtime.run(max_cycles=2)
        with engine.connect() as connection:
            assert runtime.current_snapshot() is None
            assert OperatorPort().context(connection, now=drift_time.value)["result"]["snapshot_id"] == str(
                first.snapshot_id
            )
            assert (
                connection.execute(
                    text("SELECT status FROM fao.grok_simulation_market_event WHERE snapshot_id=:id"),
                    {"id": drift.snapshot_id.value},
                ).scalar_one()
                == "SKIPPED_OUT_OF_ORDER"
            )
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    finally:
        engine.dispose()


def test_detected_disconnect_rejects_new_open_risk_after_qualified_quote():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    market = _market(at(13), at(14))
    try:
        with engine.begin() as connection:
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
            OperatorPort().submit(connection, "account.init", "disconnect-init-1", {}, market.as_of.value)
        calls = 0
        runtime: SimulationRuntime

        def capture():
            nonlocal calls
            calls += 1
            if calls == 1:
                return (market,)
            if calls == 2:
                payload = {
                    "snapshot_id": str(market.snapshot_id),
                    "snapshot_sha256": market.expected_content_sha256,
                    "action": "OPEN",
                    "direction": "LONG",
                    "strategy_version": "grok-bot-discretionary-v1",
                    "thesis": "fresh imbalance",
                    "invalidation": "imbalance disappears",
                    "target_risk": "100",
                    "exit_intent": "protected exit",
                    "stop_condition": "owner protection",
                    "max_loss": "100",
                    "target_exposure": "1",
                }
                with engine.begin() as connection:
                    OperatorPort().submit(
                        connection, "proposal.submit", "disconnect-open-1", payload, market.as_of.value
                    )
                # The first symbol has failed; the next symbol can still
                # wait/poll, but the failed symbol must already be revoked.
                runtime.capture_symbol_failed("KQ.m@SHFE.ag")
                runtime.poll_operator_commands()
                return ()
            return ()

        operator = OperatorProcessor()
        runtime = SimulationRuntime(
            engine, capture, clock=lambda: market.as_of.value, sleep=lambda _: None, operator=operator
        )
        operator.snapshot_provider = runtime.current_snapshot
        runtime.run(max_cycles=3)
        with engine.connect() as connection:
            row = connection.execute(
                text("SELECT status,error_code FROM fao.grok_operator_command WHERE request_id='disconnect-open-1'")
            ).one()
            assert row == ("FAILED", "MARKET_DISCONNECTED")
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_account")).scalar_one() == 1
    finally:
        engine.dispose()


def test_unrelated_symbol_outage_does_not_block_healthy_contract_open():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    market = _market(at(13), at(14))
    port = OperatorPort()
    operator = OperatorProcessor(
        snapshot_provider=lambda: market,
        constitution=RiskConstitution(
            "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
        ),
    )
    try:
        with engine.begin() as connection:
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
            port.submit(connection, "account.init", "variety-init-1", {}, market.as_of.value)
            operator.process_pending(connection, now=market.as_of.value)
            operator.publish_context(connection, market, market.as_of.value)
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_service
                    (singleton,status,started_at,heartbeat_at,updated_at)
                    VALUES (TRUE,'RECOVERING',:now,:now,:now)"""),
                {"now": market.as_of.value},
            )
            connection.execute(
                text(
                    "INSERT INTO fao.grok_simulation_outage(started_at,symbol,reason) VALUES (:now,:symbol,'CAPTURE_UNAVAILABLE')"
                ),
                {"now": market.as_of.value, "symbol": "KQ.m@SHFE.au"},
            )
            context = port.context(connection, now=market.as_of.value)["result"]
            assert context["proposal_eligible"] is True
            payload = {
                "snapshot_id": str(market.snapshot_id),
                "snapshot_sha256": market.expected_content_sha256,
                "action": "OPEN",
                "direction": "LONG",
                "strategy_version": "grok-bot-discretionary-v1",
                "thesis": "fresh quote imbalance",
                "invalidation": "imbalance disappears",
                "target_risk": "100",
                "exit_intent": "protected exit",
                "stop_condition": "owner protection",
                "max_loss": "100",
                "target_exposure": "1",
            }
            port.submit(connection, "proposal.submit", "healthy-ag-open-1", payload, market.as_of.value)
            operator.process_pending(connection, now=market.as_of.value)
            assert (
                connection.execute(
                    text("SELECT status FROM fao.grok_operator_command WHERE request_id='healthy-ag-open-1'")
                ).scalar_one()
                == "COMPLETED"
            )
            connection.execute(
                text(
                    "INSERT INTO fao.grok_simulation_outage(started_at,symbol,reason) VALUES (:now,:symbol,'CAPTURE_UNAVAILABLE')"
                ),
                {"now": market.as_of.value, "symbol": "KQ.m@SHFE.ag"},
            )
            context = port.context(connection, now=market.as_of.value)["result"]
            assert context["proposal_eligible"] is False
            assert context["ineligibility_reason"] == "CONTRACT_FEED_OUTAGE"
            port.submit(connection, "proposal.submit", "disconnected-ag-open-1", payload, market.as_of.value)
            operator.process_pending(connection, now=market.as_of.value)
            assert (
                connection.execute(
                    text("SELECT error_code FROM fao.grok_operator_command WHERE request_id='disconnected-ag-open-1'")
                ).scalar_one()
                == "MARKET_DISCONNECTED"
            )
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "failed,healthy",
    [
        ("KQ.m@SHFE.ag", "KQ.m@SHFE.au"),
        ("KQ.m@SHFE.au", "KQ.m@SHFE.ag"),
    ],
)
def test_healthy_quote_never_closes_another_symbols_outage(failed, healthy):
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    market = _market(at(13), at(14))
    try:
        with engine.begin() as connection:
            connection.execute(text("DELETE FROM fao.grok_simulation_outage"))
            connection.execute(text("DELETE FROM fao.grok_simulation_service"))
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_service
                    (singleton,status,started_at,heartbeat_at,updated_at)
                    VALUES (TRUE,'RECOVERING',:now,:now,:now)"""),
                {"now": market.as_of.value},
            )
            SimulationRuntime._open_outage(connection, market.as_of, "NO_QUALIFIED_SNAPSHOT", failed)
            SimulationRuntime._recovered_quote(connection, market, market.as_of, healthy)
            assert (
                connection.execute(
                    text("SELECT symbol FROM fao.grok_simulation_outage WHERE ended_at IS NULL")
                ).scalar_one()
                == failed
            )
            assert (
                connection.execute(text("SELECT status FROM fao.grok_simulation_service WHERE singleton")).scalar_one()
                == "RECOVERING"
            )
    finally:
        engine.dispose()


def test_new_durable_fill_creates_claimable_review_work_in_same_cycle():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    proposal_snapshot = _market(at(13), at(14))
    event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    available = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(event, available, same_rule_as=proposal_snapshot)
    exit_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC))
    exit_available = RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC))
    exiting = _market(exit_event, exit_available, bid="5998.0", ask="6000.0", same_rule_as=proposal_snapshot)
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("1"), Decimal("0.2")
    )
    try:
        with engine.begin() as connection:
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
            simulation = PersistentSimulation()
            simulation.initialize(connection, EntityId.new("simulation_account"), proposal_snapshot.as_of)
            simulation.accept_proposal(
                connection,
                request_key="review-work-order",
                proposal=_proposal(proposal_snapshot),
                snapshot=proposal_snapshot,
                constitution=constitution,
                now=proposal_snapshot.as_of,
            )
        operator = OperatorProcessor(constitution=constitution)
        current = [available.value]
        samples = iter((opening, exiting))

        def capture():
            sample = next(samples)
            current[0] = sample.as_of.value
            return (sample,)

        runtime = SimulationRuntime(engine, capture, clock=lambda: current[0], operator=operator)
        operator.snapshot_provider = runtime.current_snapshot
        runtime.run(max_cycles=2)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2
            fill_id = connection.execute(
                text("""SELECT f.fill_id FROM fao.grok_simulation_fill f
                JOIN fao.grok_simulation_order o USING (order_id)
                WHERE o.source_ref='local-simulation:protection'""")
            ).scalar_one()
            review_work = connection.execute(
                text("SELECT status,payload FROM fao.grok_operator_work WHERE kind='TRADE_REVIEW'")
            ).one()
            assert review_work.status == "PENDING"
            assert review_work.payload["fill_id"] == str(EntityId("fill", fill_id))
            assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == 3
        port = OperatorPort()
        review_time = current[0]
        with engine.begin() as connection:
            port.submit(connection, "tasks.claim", "claim-review-1", {"kind": "TRADE_REVIEW"}, review_time)
            operator.process_pending(connection, now=review_time)
            claim = port.task(connection, str(EntityId.deterministic("operator_task", "claim-review-1")))
            work = claim["result"]["work"]
            assert work["payload"]["fill_id"] == str(EntityId("fill", fill_id))
            port.submit(
                connection,
                "tasks.complete",
                "complete-without-review-1",
                {"work_id": work["work_id"], "claim_request_id": "claim-review-1", "outcome": {"summary": "done"}},
                review_time,
            )
            operator.process_pending(connection, now=review_time)
            premature = port.task(connection, str(EntityId.deterministic("operator_task", "complete-without-review-1")))
            assert premature["error_code"] == "REVIEW_REQUIRED"
            port.submit(
                connection,
                "review.submit",
                "stale-review-1",
                {
                    "fill_id": str(EntityId("fill", fill_id)),
                    "judgment": {"summary": "stale claim"},
                    "claim_request_id": "different-claim",
                },
                review_time,
            )
            operator.process_pending(connection, now=review_time)
            stale = port.task(connection, str(EntityId.deterministic("operator_task", "stale-review-1")))
            assert stale["error_code"] == "INVALID_INPUT"
            episode = port.reviews(connection, str(EntityId("fill", fill_id)))["result"]["reviews"][0]["episode"]
            assert episode["ready"] is False
            assert episode["missing"] == ["DECISION_SOURCE_MISSING"]
            port.submit(
                connection,
                "review.submit",
                "durable-review-1",
                {
                    "episode_id": str(EntityId.deterministic("trade_episode", "unsourced-review")),
                    "fill_id": str(EntityId("fill", fill_id)),
                    "judgment": {
                        "process_quality": "UNKNOWN",
                        "outcome_quality": "UNKNOWN",
                        "execution_quality": "UNKNOWN",
                        "market_path_quality": "UNKNOWN",
                        "findings": ["Observed protective exit"],
                        "cause_hypotheses": [],
                        "observation": "Decision source unavailable",
                    },
                    "claim_request_id": "claim-review-1",
                },
                review_time,
            )
            operator.process_pending(connection, now=review_time)
            review = port.task(connection, str(EntityId.deterministic("operator_task", "durable-review-1")))
            assert review["error_code"] == "EPISODE_INCOMPLETE"
            assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_review")).scalar_one() == 0
            assert (
                connection.execute(
                    text("SELECT status FROM fao.grok_operator_work WHERE kind='TRADE_REVIEW'")
                ).scalar_one()
                == "CLAIMED"
            )
    finally:
        engine.dispose()
