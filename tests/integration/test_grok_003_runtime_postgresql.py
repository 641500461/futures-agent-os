"""GROK-003 service recovery, singleton lease and no-data protection."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
import runpy
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.grok_simulation_runtime import (
    SimulationRuntime,
    SimulationServiceAlreadyRunning,
    TqCaptureSource,
)
from futures_agent_os.adapters import grok_simulation_runtime as runtime_module
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from test_grok_002_simulation_postgresql import _market, _proposal, at

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL via FAO_DATABASE_URL")


@pytest.fixture
def db():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        if connection.execute(text("SELECT to_regclass('fao.grok_operator_review') IS NOT NULL")).scalar_one():
            connection.execute(text("DELETE FROM fao.grok_operator_review"))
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
    try:
        yield engine
    finally:
        engine.dispose()


def _initialize(engine, when):
    account_id = EntityId.new("simulation_account")
    with engine.begin() as connection:
        PersistentSimulation().initialize(connection, account_id, when)
    return account_id


def test_existing_account_recovers_after_capture_outage_and_restart(db):
    market = _market(at(13), at(14))
    account_id = _initialize(db, market.as_of)
    samples = iter(((), (market,)))
    slept = []
    runtime = SimulationRuntime(
        db,
        capture=lambda: next(samples),
        clock=lambda: market.as_of.value,
        sleep=slept.append,
        reconnect_delays=(0.1,),
    )
    recovery = runtime.run(max_cycles=2)
    assert recovery.account.account_id == account_id
    assert recovery.account.cash == recovery.account.initial_cash
    assert recovery.protected_lots == 0
    assert slept == [0.1]
    with db.connect() as connection:
        first = connection.execute(text("SELECT reason,ended_at FROM fao.grok_simulation_outage")).one()
        assert first.reason == "NO_QUALIFIED_SNAPSHOT"
        assert first.ended_at == market.as_of.value
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
    later = market.as_of.value + timedelta(seconds=10)
    SimulationRuntime(db, capture=lambda: (market,), clock=lambda: later).run(max_cycles=1)
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_outage")).scalar_one() == 2
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_account")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 1
        assert connection.execute(text("SELECT status FROM fao.grok_simulation_service")).scalar_one() == "STOPPED"


def test_capture_reconnect_has_bounded_backoff_and_one_durable_interval(db):
    market = _market(at(13), at(14))
    _initialize(db, market.as_of)
    attempts = 0
    slept = []

    def capture():
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise RuntimeError("provider unavailable")
        return (market,)

    SimulationRuntime(
        db,
        capture=capture,
        clock=lambda: market.as_of.value,
        sleep=slept.append,
        reconnect_delays=(0.1, 0.2),
    ).run(max_cycles=4)
    assert slept == [0.1, 0.2, 0.2]
    with db.connect() as connection:
        outages = connection.execute(
            text("SELECT reason,ended_at FROM fao.grok_simulation_outage ORDER BY outage_id")
        ).all()
        assert outages == [("CAPTURE_UNAVAILABLE", market.as_of.value)]


def test_stale_snapshot_records_cursor_but_never_recovers_outage_or_fills(db):
    market = _market(at(13), at(14))
    _initialize(db, market.as_of)
    late = RecordedAt.from_datetime(market.as_of.value + timedelta(seconds=31))
    SimulationRuntime(db, capture=lambda: (market,), clock=lambda: late.value).run(max_cycles=1)
    with db.connect() as connection:
        assert (
            connection.execute(text("SELECT status FROM fao.grok_simulation_market_event")).scalar_one()
            == "SKIPPED_STALE"
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_outage WHERE ended_at IS NULL")
            ).scalar_one()
            == 1
        )


def test_stop_during_capture_skips_market_cursor_and_pending_order_fill(db):
    service = PersistentSimulation()
    approved = _market(at(13), at(14))
    _initialize(db, approved.as_of)
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        service.accept_proposal(
            connection,
            request_key="stop-before-consume",
            proposal=_proposal(approved),
            snapshot=approved,
            constitution=constitution,
            now=approved.as_of,
        )
    opening = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=approved,
    )
    stop = Event()

    def capture():
        stop.set()
        return (opening,)

    SimulationRuntime(db, capture=capture, clock=lambda: opening.as_of.value).run(stop=stop)
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_market_event")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
        assert connection.execute(text("SELECT status FROM fao.grok_simulation_order")).scalar_one() == "WORKING"
        assert connection.execute(text("SELECT status FROM fao.grok_simulation_service")).scalar_one() == "STOPPED"


def test_recovered_position_stops_on_later_quote_without_bot_and_replay_is_idempotent(db, monkeypatch):
    service = PersistentSimulation()
    approved = _market(at(13), at(14))
    account_id = _initialize(db, approved.as_of)
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        service.accept_proposal(
            connection,
            request_key="before-runtime",
            proposal=_proposal(approved),
            snapshot=approved,
            constitution=constitution,
            now=approved.as_of,
        )
    open_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC))
    open_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC))
    opening = _market(open_event, open_now, same_rule_as=approved)
    with db.begin() as connection:
        assert len(service.consume_snapshot(connection, opening, open_now)) == 1
        assert service.state(connection).positions
    exit_event = RecordedAt(datetime(2026, 8, 24, 14, 0, 6, tzinfo=UTC))
    exit_now = RecordedAt(datetime(2026, 8, 24, 14, 0, 7, tzinfo=UTC))
    exiting = _market(exit_event, exit_now, bid="5998.0", ask="6000.0", same_rule_as=approved)
    observed_symbols = []

    def capture(symbols, **kwargs):
        observed_symbols.append(symbols[0])
        kwargs["api_factory"]("test", "test").close()
        if symbols[0] == "KQ.m@SHFE.ag":
            raise RuntimeError("main moved to a new actual contract")
        assert symbols == ("SHFE.ag2606",)
        return SimpleNamespace(windows=("old-contract-certified-q4",))

    class Api:
        def close(self):
            pass

    grant = SimpleNamespace(
        varieties=frozenset(("SHFE.AG",)),
        allowed_uses=frozenset((TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION)),
        recorded_at=approved.as_of,
        effective_until=RecordedAt.from_datetime(exit_now.value + timedelta(days=1)),
    )
    source = TqCaptureSource(
        symbols=("KQ.m@SHFE.ag",),
        registry=None,
        grants=(grant,),
        rule_registry=SimpleNamespace(rules=()),
        calendar_provider=lambda _: None,
        quality_policy=None,
        root=None,
        account="",
        password="",
        api_factory=lambda _account, _password: Api(),
        clock=lambda: exit_now.value,
    )
    source._snapshot_for_window = lambda _window: exiting
    source.symbol_failure_handler = lambda symbol: observed_symbols.append(f"failed:{symbol}")
    monkeypatch.setattr(runtime_module, "capture_tq_quote_windows", capture)

    protected_capture = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts" / "run_grok_simulation_service.py"),
        run_name="grok-service-test",
    )["ProtectedCapture"](db, source, ("KQ.m@SHFE.ag",))
    recovery = SimulationRuntime(db, capture=protected_capture, clock=lambda: exit_now.value).run(max_cycles=1)
    assert observed_symbols == ["KQ.m@SHFE.ag", "failed:KQ.m@SHFE.ag", "SHFE.ag2606"]
    assert recovery.account.account_id == account_id
    assert recovery.protected_lots == 1
    with db.connect() as connection:
        assert service.state(connection).positions == ()
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_ledger")).scalar_one() == 3
    SimulationRuntime(db, capture=lambda: (exiting,), clock=lambda: exit_now.value).run(max_cycles=1)
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 2
        assert service.state(connection).positions == ()


def test_one_symbol_outage_stays_open_when_other_symbol_is_healthy(db):
    market = _market(at(13), at(14))
    later = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 1, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 2, tzinfo=UTC)),
        same_rule_as=market,
    )
    _initialize(db, market.as_of)
    service_script = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "scripts" / "run_grok_simulation_service.py"),
        run_name="grok-service-test",
    )
    service_script["record_startup_outages"](db, ("SHFE.ag2610",), market.as_of)
    with db.connect() as connection:
        assert (
            connection.execute(
                text("SELECT symbol FROM fao.grok_simulation_outage WHERE ended_at IS NULL")
            ).scalar_one()
            == "SHFE.ag2610"
        )

    class PartialCapture:
        failed_symbols = ("SHFE.ag2610",)
        snapshot_symbols = {market.snapshot_id.value: "SHFE.au2610", later.snapshot_id.value: "SHFE.au2610"}
        calls = 0

        def __call__(self):
            self.calls += 1
            if self.calls == 2:
                with db.connect() as connection:
                    assert (
                        connection.execute(text("SELECT status FROM fao.grok_simulation_service")).scalar_one()
                        == "RECOVERING"
                    )
            return (market if self.calls == 1 else later,)

    SimulationRuntime(db, capture=PartialCapture(), clock=lambda: later.as_of.value).run(max_cycles=2)
    with db.connect() as connection:
        open_rows = connection.execute(
            text("SELECT symbol,reason FROM fao.grok_simulation_outage WHERE ended_at IS NULL")
        ).all()
        assert open_rows == [("SHFE.ag2610", "CAPTURE_UNAVAILABLE")]

    recovered = _market(
        RecordedAt(datetime(2026, 8, 24, 14, 0, 3, tzinfo=UTC)),
        RecordedAt(datetime(2026, 8, 24, 14, 0, 4, tzinfo=UTC)),
        same_rule_as=market,
    )

    class RestartedCapture:
        failed_symbols = ()
        snapshot_symbols = {recovered.snapshot_id.value: "SHFE.ag2610"}

        def __call__(self):
            return (recovered,)

    SimulationRuntime(db, capture=RestartedCapture(), clock=lambda: recovered.as_of.value).run(max_cycles=1)
    with db.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM fao.grok_simulation_outage WHERE ended_at IS NULL")
            ).scalar_one()
            == 0
        )
        assert (
            connection.execute(
                text("SELECT recovered_snapshot_id FROM fao.grok_simulation_outage WHERE symbol='SHFE.ag2610'")
            ).scalar_one()
            == recovered.snapshot_id.value
        )


def test_second_instance_and_uninitialized_account_fail_closed(db):
    market = _market(at(13), at(14))
    runtime = SimulationRuntime(db, capture=lambda: (market,), clock=lambda: market.as_of.value)
    with pytest.raises(ValueError, match="not been explicitly initialized"):
        runtime.run(max_cycles=1)
    _initialize(db, market.as_of)
    with db.connect() as holder:
        assert holder.execute(text("SELECT pg_try_advisory_lock(78307938003)")).scalar_one()
        try:
            with pytest.raises(SimulationServiceAlreadyRunning):
                runtime.run(max_cycles=1)
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(78307938003)"))
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_service")).scalar_one() == 0
