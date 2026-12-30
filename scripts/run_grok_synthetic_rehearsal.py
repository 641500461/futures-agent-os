#!/usr/bin/env python3
"""SYNTHETIC rehearsal of the GROK-006 closed-trade review chain.

Runs only against a dedicated, isolated database named ``fao_grok_synthetic_*``
and refuses the production simulation database. The unchanged simulation
service, operator inbox and owner risk constitution process fixed synthetic
contract fixtures (``dataset://v1-004/synthetic``, synthetic silver 2606) under
a controlled clock. Nothing here is live market data or field acceptance
evidence, and the scripted opening proposal is not a Bot judgment.

``prepare``  proposal -> later quote entry -> protective exit -> ledger ->
             TradeEpisode -> TRADE_REVIEW work item.
``serve``    process operator commands so a real Bot can claim, read, submit
             and read back its review through the operator CLI.
``report``   read-only JSON facts for Evidence.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
import json
import os
from pathlib import Path
import re
import signal
import sys
from threading import Event
import time
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, make_url

from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_simulation_runtime import _LOCK_KEY, SimulationRuntime
from futures_agent_os.reference_market_data import ContractRuleResolver, MarketSnapshot
from futures_agent_os.shared_kernel import EntityId, Quantity, RecordedAt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_market_snapshot_contracts import calendar_resolution, quote, snapshot  # noqa: E402
from run_grok_simulation_service import owner_constitution  # noqa: E402

PRODUCTION_DATABASE = "fao_grok_simulation"
_SYNTHETIC_DATABASE = re.compile(r"fao_grok_synthetic_[a-z0-9_]{1,40}")
MARKER = "FAO SYNTHETIC REHEARSAL: synthetic fixtures only; not production, not live market evidence"
REQUEST_PREFIX = "synthetic-rehearsal-"
_BASE = datetime(2026, 8, 24, 14, 0, tzinfo=UTC)


def _stderr(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def guarded_engine(url: str | None) -> tuple[Engine, str]:
    if not url:
        raise SystemExit("--database-url or FAO_DATABASE_URL is required")
    name = make_url(url).database
    if name == PRODUCTION_DATABASE or not name or not _SYNTHETIC_DATABASE.fullmatch(name):
        raise SystemExit(f"refusing database {name!r}: rehearsal requires an isolated fao_grok_synthetic_* database")
    engine = create_engine(url)
    with engine.connect() as connection:
        actual = connection.execute(text("SELECT current_database()")).scalar_one()
    if actual != name:
        engine.dispose()
        raise SystemExit(f"connected database {actual!r} differs from the requested {name!r}")
    return engine, name


def _marker(connection: Connection) -> str | None:
    return connection.execute(
        text("SELECT shobj_description(oid,'pg_database') FROM pg_database WHERE datname=current_database()")
    ).scalar_one()


def _require_marker(engine: Engine) -> None:
    with engine.connect() as connection:
        if _marker(connection) != MARKER:
            raise SystemExit("database lacks the synthetic rehearsal marker; run prepare on a fresh database first")


def _market(event: datetime, available: datetime, *, bid: str, ask: str, same_rule_as: MarketSnapshot | None = None):
    event_at, available_at = RecordedAt(event), RecordedAt(available)
    base = quote(event=event_at, available=available_at, ingested=available_at)
    observation = replace(
        base,
        bid_price=replace(base.bid_price, amount=Decimal(bid)),
        ask_price=replace(base.ask_price, amount=Decimal(ask)),
        bid_size=Quantity("2", "lot", 0),
        ask_size=Quantity("1", "lot", 0),
    )
    market = snapshot(observations=(observation,), as_of=available_at, calendar=calendar_resolution(available_at))
    if same_rule_as is None:
        return market
    rule = ContractRuleResolver(same_rule_as.contract_rule_registry).resolve(
        same_rule_as.rule_resolution.rule.instrument, market.trading_date_resolution.trading_date, available_at
    )
    return MarketSnapshot.freeze(
        market.snapshot_id,
        available_at,
        market.trading_date_resolution,
        market.trading_calendar,
        market.observations,
        market.reference_resolutions,
        same_rule_as.contract_rule_registry,
        rule,
        market.dataset_manifest,
        market.schema_version,
        market.quality_policy,
        market.intended_purpose,
    )


class _Clock:
    def __init__(self, value: datetime) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


def _submit(engine: Engine, command: str, request_id: str, payload: dict[str, Any], now: datetime) -> str:
    """Enqueue through the same restricted port and role used by the operator CLI."""
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        return OperatorPort().submit(connection, command, request_id, payload, now)["result"]["task_id"]


def _task(engine: Engine, task_id: str) -> dict[str, Any]:
    with engine.connect() as connection:
        return OperatorPort().task(connection, task_id)


class SyntheticCapture:
    """Script the quote sequence around the operator inbox of the real service loop."""

    def __init__(self, engine: Engine, clock: _Clock) -> None:
        self.engine, self.clock = engine, clock
        self.runtime: SimulationRuntime | None = None
        self.step = 0
        self.strong = _market(_BASE - timedelta(hours=1), _BASE, bid="5999.0", ask="6001.0")
        self.proposal_task: str | None = None
        self.snapshots: list[MarketSnapshot] = []

    def __call__(self) -> tuple[MarketSnapshot, ...]:
        assert self.runtime is not None
        step, self.step = self.step, self.step + 1
        if step == 0:
            self.clock.value = _BASE + timedelta(milliseconds=500)
            result = self.strong
        elif step == 1:
            self.clock.value = _BASE + timedelta(milliseconds=800)
            self.proposal_task = _submit(
                self.engine,
                "proposal.submit",
                f"{REQUEST_PREFIX}open-1",
                {
                    "snapshot_id": str(self.strong.snapshot_id),
                    "snapshot_sha256": self.strong.expected_content_sha256,
                    "action": "OPEN",
                    "direction": "LONG",
                    "strategy_version": "grok-bot-discretionary-v1",
                    "thesis": "SYNTHETIC REHEARSAL scripted proposal (not a Bot judgment): quote imbalance",
                    "invalidation": "SYNTHETIC REHEARSAL: imbalance disappears",
                    "target_risk": "100",
                    "exit_intent": "SYNTHETIC REHEARSAL: exit on owner protection",
                    "stop_condition": "Use deterministic owner protection",
                    "max_loss": "100",
                    "target_exposure": "1",
                },
                self.clock.value,
            )
            self.runtime.poll_operator_commands()
            decision = _task(self.engine, self.proposal_task)
            if decision["status"] != "COMPLETED" or decision["result"].get("decision") != "TRADE":
                raise RuntimeError(f"synthetic proposal was not accepted: {decision}")
            self.clock.value = _BASE + timedelta(seconds=2, milliseconds=500)
            result = _market(
                _BASE + timedelta(seconds=1),
                _BASE + timedelta(seconds=2),
                bid="5999.0",
                ask="6001.0",
                same_rule_as=self.strong,
            )
        elif step == 2:
            with self.engine.connect() as connection:
                stop = connection.execute(text("SELECT stop_price FROM fao.grok_simulation_lot")).scalar_one()
            bid = Decimal(stop).quantize(Decimal("0.1"), rounding=ROUND_FLOOR)
            self.clock.value = _BASE + timedelta(seconds=7, milliseconds=500)
            result = _market(
                _BASE + timedelta(seconds=6),
                _BASE + timedelta(seconds=7),
                bid=str(bid),
                ask=str(bid + Decimal("2.0")),
                same_rule_as=self.strong,
            )
        else:
            raise RuntimeError("synthetic quote sequence exhausted")
        self.snapshots.append(result)
        return (result,)


def prepare(engine: Engine, name: str) -> dict[str, Any]:
    with engine.begin() as connection:
        populated = connection.execute(
            text("""SELECT (SELECT count(*) FROM fao.grok_simulation_account)
                + (SELECT count(*) FROM fao.grok_operator_command)
                + (SELECT count(*) FROM fao.grok_simulation_market_event)""")
        ).scalar_one()
        if populated:
            raise SystemExit("prepare requires a freshly migrated, empty rehearsal database")
        connection.execute(text(f"COMMENT ON DATABASE \"{name}\" IS '{MARKER}'"))
    clock = _Clock(_BASE - timedelta(seconds=1))
    init_task = _submit(engine, "account.init", f"{REQUEST_PREFIX}account-init", {}, clock.value)
    capture = SyntheticCapture(engine, clock)
    operator = OperatorProcessor(constitution=owner_constitution())
    runtime = SimulationRuntime(engine, capture, clock=clock, operator=operator, sleep=lambda _: None)
    capture.runtime = runtime
    operator.snapshot_provider = runtime.current_snapshot
    operator.snapshot_resolver = runtime.snapshot_for_id
    runtime.run(max_cycles=3)
    summary = report(engine, name)
    # The service loop records capture exceptions as outages, so verify the owner facts explicitly.
    counts, episodes = summary["counts"], summary["episodes"]
    problems = [
        message
        for failed, message in (
            (capture.proposal_task is None or capture.step != 3, "synthetic quote sequence did not complete"),
            (counts["grok_simulation_fill"] != 2, "expected one entry and one protective exit fill"),
            (counts["grok_simulation_lot"] != 0, "position did not close"),
            (len(episodes) != 1 or not episodes[0]["episode"]["ready"], "closed TradeEpisode is not ready"),
            (
                [(row["kind"], row["status"]) for row in summary["work"] if row["kind"] == "TRADE_REVIEW"]
                != [("TRADE_REVIEW", "PENDING")],
                "expected one pending TRADE_REVIEW work item",
            ),
        )
        if failed
    ]
    if problems:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True, default=str))
        raise SystemExit("synthetic rehearsal failed: " + "; ".join(problems))
    assert capture.proposal_task is not None
    summary["prepare"] = {
        "account_init_task": _task(engine, init_task),
        "proposal_task": _task(engine, capture.proposal_task),
        "synthetic_snapshots": [
            {
                "snapshot_id": str(item.snapshot_id),
                "as_of": item.as_of.value.isoformat(),
                "bid": str(item.observations[0].bid_price.amount),
                "ask": str(item.observations[0].ask_price.amount),
                "source": item.dataset_manifest.provenance.source_name,
                "source_uri": item.dataset_manifest.provenance.source_uri,
            }
            for item in capture.snapshots
        ],
    }
    return summary


def serve(engine: Engine, *, duration_seconds: int, interval_seconds: float) -> dict[str, Any]:
    _require_marker(engine)
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda _signal, _frame: stopping.set())
    signal.signal(signal.SIGINT, lambda _signal, _frame: stopping.set())
    processor = OperatorProcessor(constitution=owner_constitution())
    processed = 0
    deadline = time.monotonic() + duration_seconds
    with engine.connect() as lock_connection:
        if not lock_connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_KEY}).scalar_one():
            raise SystemExit("another processor already owns this rehearsal database")
        try:
            _stderr(f"synthetic rehearsal processor running for {duration_seconds}s")
            while not stopping.is_set() and time.monotonic() < deadline:
                with engine.begin() as connection:
                    count = processor.process_pending(connection, now=datetime.now(UTC), limit=100)
                if count:
                    processed += count
                    _stderr(f"{datetime.now(UTC).isoformat()} processed {count} operator command(s)")
                stopping.wait(interval_seconds)
        finally:
            lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_KEY})
    return {"processed_commands": processed}


_ID_NAMESPACES = {
    "account_id": "simulation_account",
    "order_id": "order",
    "fill_id": "fill",
    "work_id": "agent_work_task",
}


def _plain(key: str, value: Any) -> Any:
    if key in _ID_NAMESPACES and isinstance(value, UUID):
        return str(EntityId(_ID_NAMESPACES[key], value))
    if isinstance(value, (int, bool, type(None), dict, list)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _rows(connection: Connection, sql: str) -> list[dict[str, Any]]:
    return [
        {key: _plain(key, value) for key, value in row.items()}
        for row in connection.execute(text(sql)).mappings().all()
    ]


def report(engine: Engine, name: str) -> dict[str, Any]:
    with engine.connect() as connection:
        fills = _rows(
            connection,
            """SELECT f.fill_id,o.source_ref AS order_source,f.instrument,f.direction,f.quantity,f.price,f.fee,
            f.filled_at FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING (order_id)
            ORDER BY f.filled_at,f.fill_id""",
        )
        protective = [row for row in fills if row["order_source"] == "local-simulation:protection"]
        episodes = []
        for row in protective:
            fill_id = row["fill_id"]
            episode = OperatorPort().reviews(connection, fill_id)["result"]["reviews"][0]
            episodes.append(
                {
                    "fill_id": fill_id,
                    "reviewed_at": episode["reviewed_at"],
                    "episode": {
                        key: episode["episode"].get(key)
                        for key in (
                            "episode_id",
                            "ready",
                            "missing",
                            "instrument",
                            "entry_fill_id",
                            "entry_quantity",
                            "stop_price",
                            "realized_pnl",
                            "fees",
                            "net_pnl",
                            "review_facts_total",
                            "review",
                        )
                    },
                }
            )
        return {
            "database": name,
            "marker": _marker(connection),
            "alembic_revision": connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one(),
            "account": _rows(
                connection,
                "SELECT account_id,initial_cash,cash,realized_pnl,fees,created_at FROM fao.grok_simulation_account",
            ),
            "counts": {
                table: connection.execute(text(f"SELECT count(*) FROM fao.{table}")).scalar_one()
                for table in (
                    "grok_simulation_order",
                    "grok_simulation_fill",
                    "grok_simulation_ledger",
                    "grok_simulation_lot",
                    "grok_simulation_market_event",
                    "grok_learning_episode",
                    "grok_learning_source_fact",
                    "grok_learning_trade_review",
                    "grok_learning_lesson_candidate",
                    "grok_operator_review",
                )
            },
            "orders": _rows(
                connection,
                "SELECT order_id,source_ref,direction,quantity,status FROM fao.grok_simulation_order ORDER BY order_id",
            ),
            "fills": fills,
            "ledger": _rows(
                connection,
                "SELECT entry_type,amount,currency FROM fao.grok_simulation_ledger ORDER BY recorded_at,entry_type",
            ),
            "episodes": episodes,
            "work": _rows(
                connection,
                """SELECT work_id,kind,status,claim_request_id,payload,created_at,updated_at
                FROM fao.grok_operator_work ORDER BY created_at,work_id""",
            ),
            "commands": _rows(
                connection,
                """SELECT request_id,command,status,error_code,submitted_at,processed_at
                FROM fao.grok_operator_command ORDER BY submitted_at,request_id""",
            ),
            "execution_authority": False,
        }


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    result.add_argument("action", choices=("prepare", "serve", "report"))
    result.add_argument("--database-url", default=os.environ.get("FAO_DATABASE_URL"))
    result.add_argument("--duration-seconds", type=int, default=1800)
    result.add_argument("--interval-seconds", type=float, default=2.0)
    return result


def main() -> int:
    args = parser().parse_args()
    engine, name = guarded_engine(args.database_url)
    try:
        if args.action == "prepare":
            output = prepare(engine, name)
        elif args.action == "serve":
            if not 1 <= args.duration_seconds <= 14400 or not 0.2 <= args.interval_seconds <= 60:
                raise SystemExit("duration must be 1-14400 seconds and interval 0.2-60 seconds")
            output = serve(engine, duration_seconds=args.duration_seconds, interval_seconds=args.interval_seconds)
        else:
            _require_marker(engine)
            output = report(engine, name)
    finally:
        engine.dispose()
    print(json.dumps(output, ensure_ascii=False, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
