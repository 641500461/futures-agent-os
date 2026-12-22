#!/usr/bin/env python3
"""Run exact configured live-quote simulation markets with selected evidence."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo
import json
import signal
from threading import Event, Thread
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.adapters.live_pilot_simulation import LivePilotSimulation
from futures_agent_os.adapters.pilot_startup_registry import (
    pilot_startup_registry,
    read_pilot_identities,
    read_pilot_identity,
    configured_symbols,
)
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.adapters.tqsdk_readiness import load_tq_source_use_grants
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.adapters.tqsdk_ram_snapshot import RamExecutionSnapshots
from futures_agent_os.adapters.tqsdk_ram_stream import stream_tq_research_quotes
from futures_agent_os.adapters.tqsdk_session_status import observed_open_calendar, assess_tq_session
from futures_agent_os.reference_market_data.event_quote_retention import QuoteSample, RollingQuoteBuffer
from futures_agent_os.shared_kernel import RecordedAt, Failure

ROOT = Path(__file__).resolve().parents[1]


def opening_schedule_delay_seconds(config):
    """Opt in only the currently authorized exact Main experiment scope."""
    if "opening_schedule_delay_seconds" in config:
        value = config["opening_schedule_delay_seconds"]
        if config.get("real_routing_enabled") is not False or type(value) is not int or value != 90:
            raise ValueError("EXPLICIT_SIMULATION_OPENING_DELAY_REQUIRED")
        return value
    instruments = config.get("instruments")
    return (
        90
        if (
            config.get("decision_scope") == "main-lh-i-simulation"
            and isinstance(instruments, list)
            and len(instruments) == 2
            and all(isinstance(item, str) for item in instruments)
            and set(instruments) == {"DCE.LH2701", "DCE.I2701"}
        )
        else 0
    )


def small_future_quote_retry_enabled(config):
    """Use shorter source rereads only for this exact simulation Main scope."""
    if isinstance(config, dict) and "retry_small_future_quotes" in config:
        value = config["retry_small_future_quotes"]
        if config.get("real_routing_enabled") is not False or type(value) is not bool:
            raise ValueError("EXPLICIT_SIMULATION_QUOTE_RETRY_REQUIRED")
        return value
    return (
        isinstance(config, dict)
        and config.get("real_routing_enabled") is False
        and opening_schedule_delay_seconds(config) == 90
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--duration-seconds", type=float)
    parser.add_argument("--main-config", type=Path)
    parser.add_argument("--runtime", type=Path, default=ROOT / ".runtime/maint003")
    args = parser.parse_args()
    run = args.runtime
    account, password = load_tq_credentials(ROOT / ".runtime/tqsdk.toml")
    config = json.loads(args.main_config.read_text()) if args.main_config is not None else None
    symbols = configured_symbols(run)
    if config is not None:
        configured = {instrument.upper() for instrument in config["instruments"]}
        symbols = tuple(symbol for symbol in symbols if symbol.upper() in configured)
        if {symbol.upper() for symbol in symbols} != configured:
            raise ValueError("configured Main instruments require exact startup rules")

    def single_identity(symbol):
        return read_pilot_identity(symbol, account=account, password=password)

    read_identity = (
        read_pilot_identities(symbols, account=account, password=password).__getitem__
        if len(symbols) > 2
        else single_identity
    )
    registry, identity_sources = pilot_startup_registry(run, symbols=symbols, read_identity=read_identity)
    print(json.dumps({"startup_identity_sources": identity_sources}), flush=True)
    from futures_agent_os.adapters.tqsdk_session_status import fetch_tq_trading_days

    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    trading_days = fetch_tq_trading_days(
        start_date=today, end_date=today + timedelta(days=10), account=account, password=password
    )
    now = datetime.now(UTC)
    rules = load_tq_contract_rule_registry(
        run / "rules.json", instrument_registry=registry, as_of=RecordedAt.from_datetime(now)
    )
    grants = load_tq_source_use_grants(run / "grant.json")
    snapshots = RamExecutionSnapshots(registry=registry, rules=rules, grants=grants, maximum_contracts=len(symbols))
    buffer = RollingQuoteBuffer(started_at=now, max_contracts=len(symbols))
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp")
    pilot = LivePilotSimulation(instruments=tuple(symbol.upper() for symbol in symbols))
    with engine.begin() as connection:
        pilot.initialize(connection, RecordedAt.from_datetime(now))
    with engine.connect() as connection:
        saved_sources = (
            connection.execute(
                text("""
            SELECT DISTINCT ON (actual_contract) actual_contract,payload->'daily_source_quote' AS quote, COALESCE(payload->>'daily_source_trading_date',payload#>>'{snapshot,dynamic_price_limit_context,fact,trading_date,value}') AS trading_date
            FROM fao.maint003_event_evidence WHERE payload->'daily_source_quote' IS NOT NULL
            ORDER BY actual_contract,event_at DESC,event_id DESC
        """)
            )
            .mappings()
            .all()
        )
    for saved in saved_sources:
        snapshots.seed_daily_source(saved["quote"], trading_date=saved["trading_date"])
    restored_contracts = {saved["actual_contract"].upper() for saved in saved_sources}
    for path in sorted(run.glob("seed-DCE.*.json")):
        payload = json.loads(path.read_text())
        if payload["actual_contract"].upper() not in restored_contracts:
            snapshots.seed_daily_source(payload)
    stopper = Event()
    signal.signal(signal.SIGTERM, lambda *_: stopper.set())
    main = None
    current_q4 = None
    ingress = None
    datasets_by_snapshot = None
    if args.main_config is not None:
        from futures_agent_os.adapters.main_market_ingress import MainMarketIngress
        from futures_agent_os.adapters.quote_review_path import QuoteReviewPath
        from futures_agent_os.agent_orchestration import bar_review
        from futures_agent_os.adapters.main_market_evidence import MainMarketEvidence, MainMarketDatasetCache
        from futures_agent_os.adapters.internal_deployment import installed_scheduler
        from futures_agent_os.adapters.grok_simulation_runtime import SimulationRuntime
        from futures_agent_os.portfolio_risk import RiskConstitution
        from futures_agent_os.shared_kernel import canonical_sha256
        from decimal import Decimal

        assert config is not None
        quote_path = (
            QuoteReviewPath()
            if bar_review.enabled(json.loads(Path(config["execution_policy"]).read_text()))
            else None
        )
        ingress = MainMarketIngress(
            account_id=config["account_id"],
            decision_scope=config["decision_scope"],
            instruments=tuple(config["instruments"]),
            quote_path=quote_path,
        )
        datasets_by_snapshot = MainMarketDatasetCache(tuple(config["instruments"]))
        evidence = MainMarketEvidence(datasets_by_snapshot)
        risk_values = {
            "version": "1",
            "maximum_single_loss": "1000",
            "maximum_margin": "1000000",
            "maximum_quantity": "1",
            "maximum_daily_drawdown": "10000",
        }
        constitution = RiskConstitution(
            "grok-persistent-simulation-v1",
            1,
            canonical_sha256(risk_values),
            Decimal("1000"),
            Decimal("1000000"),
            Decimal("1"),
            Decimal("0.20"),
            max_daily_drawdown=Decimal("10000"),
        )
        with engine.begin() as connection:
            evidence.initialize(connection)
            SimulationRuntime._start(connection, RecordedAt.from_datetime(datetime.now(UTC)))
        main = installed_scheduler(
            engine,
            args.main_config,
            ingress.current,
            constitution,
            calendar_events=ingress.events,
            first_schedule_delay_seconds=opening_schedule_delay_seconds(config),
            market_projection=ingress.projection,
            quote_path=quote_path,
            record_submission_evidence=evidence,
        )
        from futures_agent_os.learning_review.canonical_trade_reviews import CanonicalReviewPublisher
        from futures_agent_os.learning_review.legacy_pilot_reviews import LegacyPilotReviewPublisher

        publisher = CanonicalReviewPublisher(
            account_id=config["account_id"],
            instruments=tuple(config["instruments"]),
            strategy_ref=config["strategy_ref"],
            decision_scope=config["decision_scope"],
        )

        legacy_publisher = LegacyPilotReviewPublisher(
            account_id=config["account_id"],
            instruments=tuple(config["instruments"]),
            decision_scope=config["decision_scope"],
        )

        def publish_reviews():
            while not stopper.is_set():
                for name, current_publisher in (("canonical", publisher), ("legacy_pilot", legacy_publisher)):
                    try:
                        with engine.begin() as connection:
                            current_publisher.publish(connection, as_of=datetime.now(UTC))
                    except Exception as error:
                        print(json.dumps({f"{name}_review_error": type(error).__name__}), flush=True)
                stopper.wait(10)

        Thread(target=publish_reviews, name="main-trade-review", daemon=True).start()
        from futures_agent_os.adapters.pilot_current_q4 import CurrentQ4Server

        def scheduler_status():
            return {
                item.instrument: {
                    "thread_alive": item.thread is not None and item.thread.is_alive(),
                    "error_present": item.last_error is not None,
                }
                for item in main.schedulers
            }

        main.start(stopper)
        current_q4 = CurrentQ4Server.start(
            ROOT / ".runtime/maint004", ingress, config["config_version"], rules, scheduler_status
        )
        print(
            json.dumps(
                {"main_runtime": "STARTED", "scope": config["decision_scope"], "instruments": config["instruments"]}
            ),
            flush=True,
        )

        def report_main_state():
            previous = object()
            while not stopper.is_set():
                error = main.last_error
                if error != previous:
                    print(json.dumps({"main_runtime_error": error}), flush=True)
                    previous = error
                stopper.wait(5)

        Thread(target=report_main_state, name="main-status", daemon=True).start()
    last_assessment = {}
    last_status = {}

    def status(symbol, reason):
        if last_status.get(symbol) != reason:
            print(json.dumps({"symbol": symbol, "status": reason, "at": datetime.now(UTC).isoformat()}), flush=True)
            last_status[symbol] = reason

    def consume(fact):
        nonlocal trading_days
        source_day = fact.source_time.astimezone(ZoneInfo("Asia/Shanghai")).date()
        if source_day < trading_days.rows[0][0] or source_day >= trading_days.rows[-1][0] - timedelta(days=2):
            trading_days = fetch_tq_trading_days(
                start_date=source_day, end_date=source_day + timedelta(days=10), account=account, password=password
            )
            status(fact.actual_contract, "CALENDAR_REFRESHED_WAITING_FOR_FRESH_QUOTE")
            return
        buffer.observe(
            QuoteSample(
                fact.actual_contract,
                fact.source_time,
                fact.acquired_at,
                {k: v for k, v in fact.to_dict().items() if k != "acquired_at"},
                fact.source_ref,
            )
        )
        session = assess_tq_session(fact)
        if not session.is_open:
            status(fact.actual_contract, session.reason)
            return
        reference = registry.resolve(fact.actual_contract, RecordedAt.from_datetime(fact.acquired_at))
        if isinstance(reference, Failure):
            raise ValueError(reference.message)
        try:
            calendar = observed_open_calendar(fact, reference.target.variety, trading_days=trading_days)
            snapshot = snapshots.observe(fact, calendar=calendar)
        except ValueError as error:
            status(fact.actual_contract, "WAITING_FOR_QUALIFIED_WINDOW:" + str(error))
            return
        if snapshot is None:
            return
        previous = last_assessment.get(fact.actual_contract)
        assess = previous is None or fact.acquired_at - previous >= timedelta(seconds=60)
        if main is not None:
            from futures_agent_os.adapters.grok_simulation_runtime import SimulationRuntime

            assert ingress is not None
            assert datasets_by_snapshot is not None
            datasets_by_snapshot.record(snapshot, snapshots.last_datasets)
            ingress.publish(snapshot)
            with engine.begin() as connection:
                SimulationRuntime._recovered_quote(
                    connection, snapshot, RecordedAt.from_datetime(fact.acquired_at), fact.actual_contract
                )
                SimulationRuntime._heartbeat(connection, RecordedAt.from_datetime(fact.acquired_at))
                exposure = pilot.has_exposure(connection)
            if exposure:
                main.market_event(snapshot, now=RecordedAt.from_datetime(fact.acquired_at), record_evidence=evidence)
            return
        with engine.begin() as connection:
            event = pilot.process(
                connection,
                snapshot,
                buffer,
                assess=assess and not (run / "main-takeover.json").exists(),
                selected_datasets=snapshots.last_datasets,
            )
        if assess:
            last_assessment[fact.actual_contract] = fact.acquired_at
        if event:
            print(
                json.dumps(
                    {k: event[k] for k in ("actual_contract", "outcome", "reason", "explanation")},
                    ensure_ascii=False,
                    default=str,
                ),
                flush=True,
            )

    def observe(fact):
        try:
            consume(fact)
        except Exception as error:
            print(json.dumps({"consumer_error": type(error).__name__, "message": str(error)[:300]}), flush=True)
            raise

    try:
        stream_tq_research_quotes(
            symbols,
            grants=grants,
            on_quote=observe,
            on_status=status,
            duration_seconds=args.duration_seconds,
            account=account,
            password=password,
            should_stop=stopper.is_set,
            retry_small_future_quotes=small_future_quote_retry_enabled(config),
        )
    finally:
        stopper.set()
        if current_q4 is not None:
            current_q4.close()
        engine.dispose()


if __name__ == "__main__":
    main()
