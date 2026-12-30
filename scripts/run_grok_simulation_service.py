#!/usr/bin/env python3
"""Run the local research-only persistent simulation service.

The fixed account must be explicitly initialized through an owner command.
The service never sends orders to a broker or exchange.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
from typing import Any, Callable, Iterator
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from futures_agent_os.adapters.grok_operator import OperatorProcessor
from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
from futures_agent_os.adapters.tqsdk_calendar_roll import roll_simulation_calendar
from futures_agent_os.adapters.tqsdk_contract_metadata import read_tq_contract_metadata
from futures_agent_os.adapters.tqsdk_contract_metadata import TqContractMetadataCandidate
from futures_agent_os.adapters.tqsdk_instrument_registry import build_tq_instrument_registry
from futures_agent_os.adapters.tqsdk_quotes import TqQuoteError, _identity, load_tq_credentials
from futures_agent_os.adapters.tqsdk_readiness import load_tq_source_use_grants
from futures_agent_os.adapters.tqsdk_rule_release import load_tq_contract_rule_registry
from futures_agent_os.adapters.tqsdk_dynamic_rule_release import (
    DynamicRuleRelease,
    TQ_DYNAMIC_RULE_RELEASE_SCHEMA,
    load_tq_dynamic_rule_release,
)
from futures_agent_os.adapters.grok_simulation_runtime import SimulationRuntime, TqCaptureSource, _LOCK_KEY
from futures_agent_os.adapters.tqsdk_use_admission import TqUse
from futures_agent_os.reference_market_data import (
    DailyPriceLimitFact,
    MarketQualityPolicy,
    PurposeFreshnessPolicy,
    SessionPhase,
    SnapshotPurpose,
    TradingDateService,
)
from futures_agent_os.shared_kernel import EntityId, Failure, RecordedAt, ShanghaiTimestamp, TradingDate
from futures_agent_os.shared_kernel import canonical_sha256
from futures_agent_os.portfolio_risk import RiskConstitution


@dataclass(frozen=True, slots=True)
class StartupCandidates:
    candidates: tuple[TqContractMetadataCandidate, ...]
    failed: tuple[tuple[str, str], ...]
    admitted: tuple[tuple[str, TqContractMetadataCandidate], ...] = ()


def _scope(symbol: str) -> str:
    exchange, variety, _ = _identity(symbol)
    return f"{exchange.value}.{variety}"


def _rule_projection(path: Path, contracts: frozenset[str]) -> dict[str, Any]:
    """Project a reviewed release only to exact contracts with validated metadata."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("rule release is unreadable JSON") from error
    if not isinstance(payload, dict):
        raise ValueError("rule release must be an object")
    schema = payload.get("schema_version")
    if schema == TQ_DYNAMIC_RULE_RELEASE_SCHEMA:
        field = "economic_rules"
    elif schema == "tqsdk-contract-rule-release-v1":
        field = "rules"
    else:
        raise ValueError("rule release schema is unsupported")
    raw = payload.get(field)
    if not isinstance(raw, list) or not raw:
        raise ValueError("rule release requires rules")
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("actual_contract"), str):
            raise ValueError("rule release contains an unscoped rule")
    selected = [item for item in raw if item["actual_contract"].upper() in contracts]
    if not selected:
        raise ValueError("no reviewed rule for this exact contract")
    projected = {**payload, field: selected}
    if schema == TQ_DYNAMIC_RULE_RELEASE_SCHEMA and "simulation_open_grants" in payload:
        grants = payload["simulation_open_grants"]
        if not isinstance(grants, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("actual_contract"), str) for item in grants
        ):
            raise ValueError("dynamic release contains an unscoped OPEN grant")
        projected["simulation_open_grants"] = [item for item in grants if item["actual_contract"].upper() in contracts]
    return projected


@contextmanager
def _temporary_json(payload: dict[str, Any]) -> Iterator[Path]:
    with TemporaryDirectory(prefix="fao-grok-authority-") as directory:
        path = Path(directory) / "projection.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        yield path


def _load_scoped_rules(path: Path, registry, candidates: tuple[TqContractMetadataCandidate, ...], now: RecordedAt):
    contracts = frozenset(candidate.actual_contract.upper() for candidate in candidates)
    projected = _rule_projection(path, contracts)
    with _temporary_json(projected) as scoped_path:
        if projected["schema_version"] == TQ_DYNAMIC_RULE_RELEASE_SCHEMA:
            return load_tq_dynamic_rule_release(scoped_path, instrument_registry=registry, as_of=now)
        return load_tq_contract_rule_registry(scoped_path, instrument_registry=registry, as_of=now)


def _scoped_calendar_template(template: dict[str, Any], scopes: frozenset[str]) -> dict[str, Any]:
    schedules = template.get("schedules")
    if not isinstance(schedules, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("variety"), str) for item in schedules
    ):
        raise ValueError("calendar schedules must carry a variety")
    selected = [item for item in schedules if item["variety"] in scopes]
    if not selected:
        raise ValueError("no dated calendar template for this variety")
    return {**template, "schedules": selected}


def select_startup_candidates(
    symbols: tuple[str, ...],
    grants,
    now: RecordedAt,
    account: str,
    password: str,
    rule_file: Path,
    calendar_template: dict[str, Any],
    *,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> StartupCandidates:
    """Admit each symbol independently against facts visible after its probe."""
    required = {TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION}
    accepted: list[TqContractMetadataCandidate] = []
    admitted: list[tuple[str, TqContractMetadataCandidate]] = []
    failed: list[tuple[str, str]] = []
    for symbol in symbols:
        scope = _scope(symbol)
        now = RecordedAt.from_datetime(clock())
        effective = [
            grant
            for grant in grants
            if scope in grant.varieties
            and required.issubset(grant.allowed_uses)
            and grant.recorded_at.value <= now.value < grant.effective_until.value
        ]
        if len(effective) != 1:
            failed.append((symbol, "GRANT_UNAVAILABLE"))
            continue
        try:
            candidate = metadata_with_reconnect(symbol, account, password)
            candidate_registry = build_tq_instrument_registry((candidate,))
        except TqQuoteError, ValueError, TypeError, OSError:
            failed.append((symbol, "METADATA_UNAVAILABLE"))
            continue
        now = RecordedAt.from_datetime(clock())
        if candidate.acquired_at > now.value:
            failed.append((symbol, "METADATA_UNAVAILABLE"))
            continue
        effective = [
            grant
            for grant in grants
            if scope in grant.varieties
            and required.issubset(grant.allowed_uses)
            and grant.recorded_at.value <= now.value < grant.effective_until.value
        ]
        if len(effective) != 1:
            failed.append((symbol, "GRANT_UNAVAILABLE"))
            continue
        try:
            _load_scoped_rules(rule_file, candidate_registry, (candidate,), now)
        except ValueError, TypeError, OSError:
            failed.append((symbol, "RULE_UNAVAILABLE"))
            continue
        try:
            scoped = _scoped_calendar_template(calendar_template, frozenset((scope,)))
            rolled = roll_simulation_calendar(scoped, now=now.value)
            with _temporary_json(rolled) as calendar_path:
                load_tq_trading_calendar(calendar_path, instrument_registry=candidate_registry, as_of=now)
        except ValueError, TypeError, OSError, KeyError:
            failed.append((symbol, "CALENDAR_UNAVAILABLE"))
            continue
        accepted.append(candidate)
        admitted.append((symbol, candidate))
    unique: list[TqContractMetadataCandidate] = []
    seen: set[str] = set()
    for candidate in accepted:
        if candidate.actual_contract.upper() not in seen:
            unique.append(candidate)
            seen.add(candidate.actual_contract.upper())
    return StartupCandidates(tuple(unique), tuple(failed), tuple(admitted))


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--symbols", nargs="+", required=True)
    result.add_argument("--credentials-file", type=Path, required=True)
    result.add_argument("--grant-file", type=Path, required=True)
    result.add_argument("--rule-file", type=Path, required=True)
    result.add_argument("--calendar-template", type=Path, required=True)
    result.add_argument("--calendar-output", type=Path, required=True)
    result.add_argument("--root", type=Path, required=True)
    result.add_argument("--database-url", default=os.environ.get("FAO_DATABASE_URL"))
    result.add_argument("--duration-seconds", type=int, default=15)
    result.add_argument("--internal-config", type=Path, help="Explicit installed ARCH007 simulation-only composition")
    return result


def subscribed_symbols(configured: tuple[str, ...], actual_contracts: tuple[str, ...]) -> tuple[str, ...]:
    """Keep every durable exact-contract position subscribed after main rolls."""
    symbols = list(configured)
    for contract in actual_contracts:
        exchange, variety, is_main = _identity(contract)
        if is_main:
            raise ValueError("durable simulation exposure must bind an actual contract")
        suffix = contract.split(".", 1)[1][len(variety) :]
        source_code = variety if exchange.value in ("CZCE", "CFFEX") else variety.lower()
        direct = f"{exchange.value}.{source_code}{suffix}"
        if direct not in symbols:
            symbols.append(direct)
    return tuple(symbols)


def capture_symbol_candidates(startup: StartupCandidates) -> dict[str, TqContractMetadataCandidate]:
    """Prebind exact direct aliases from admitted metadata for later durable exposure."""
    bindings = dict(startup.admitted)
    for candidate in startup.candidates:
        direct = subscribed_symbols((), (candidate.actual_contract,))[0]
        bindings.setdefault(direct, candidate)
    return bindings


def durable_exposure(engine: Engine) -> tuple[str, ...]:
    with engine.connect() as connection:
        return tuple(
            row[0]
            for row in connection.execute(
                text("""SELECT instrument FROM fao.grok_simulation_lot
            UNION SELECT instrument FROM fao.grok_simulation_order
            WHERE source_ref='local-simulation:grok-002' AND status IN ('WORKING','PARTIALLY_FILLED')""")
            )
        )


def record_startup_outages(engine: Engine, symbols: tuple[str, ...], now: RecordedAt) -> None:
    """Record a failed bootstrap only when no service owns the account."""
    with engine.begin() as connection:
        if not connection.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _LOCK_KEY}).scalar_one():
            raise SystemExit("fixed simulation service already running")
        for symbol in dict.fromkeys(symbols):
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_outage(started_at,symbol,reason)
                SELECT :now,:symbol,'CAPTURE_UNAVAILABLE'
                WHERE NOT EXISTS (SELECT 1 FROM fao.grok_simulation_outage
                    WHERE ended_at IS NULL AND symbol=:symbol)"""),
                {"now": now.value, "symbol": symbol},
            )


def validate_recovered_dynamic_authority(
    engine: Engine,
    rules: DynamicRuleRelease,
    registry,
    calendar,
    now: RecordedAt,
    instruments: frozenset[str] | None = None,
) -> None:
    """Keep durable Q4 anchors and exposure under reviewed authority after restart."""
    with engine.connect() as connection:
        all_lots = (
            connection.execute(
                text("""SELECT l.instrument,l.multiplier,l.trading_date,o.accepted_at,o.rule_id
                FROM fao.grok_simulation_lot l
                JOIN fao.grok_simulation_fill f ON f.fill_id=l.source_fill_id
                JOIN fao.grok_simulation_order o ON o.order_id=f.order_id""")
            )
            .mappings()
            .all()
        )
        all_pending = (
            connection.execute(
                text("""SELECT instrument,multiplier,accepted_at,rule_id FROM fao.grok_simulation_order
            WHERE source_ref='local-simulation:grok-002' AND status IN ('WORKING','PARTIALLY_FILLED')""")
            )
            .mappings()
            .all()
        )
        lots = tuple(row for row in all_lots if instruments is None or row["instrument"] in instruments)
        pending = tuple(row for row in all_pending if instruments is None or row["instrument"] in instruments)
        exposed = {row["instrument"] for row in lots} | {row["instrument"] for row in pending}
        fact_instruments = list(instruments if instruments is not None else exposed)
        facts = (
            connection.execute(
                text("""SELECT instrument,trading_date,fact_sha256,policy_sha256,economic_sha256
            FROM fao.grok_daily_price_limit WHERE instrument = ANY(:instruments)"""),
                {"instruments": fact_instruments},
            )
            .mappings()
            .all()
        )
    reviewed = {rule.content_sha256: rule for rule in rules.rules}
    anchored = {row["instrument"] for row in facts}
    reviewed_policies = {
        policy.content_sha256 for policy in (rules.policy, *rules.historical_policies, *rules.future_policies)
    }
    if any(row["policy_sha256"] not in reviewed_policies or row["economic_sha256"] not in reviewed for row in facts):
        raise ValueError("durable daily-limit authority is absent from reviewed history")
    for fact in facts:
        date = TradingDate(fact["trading_date"])
        outcome = registry.resolve(fact["instrument"], now)
        if isinstance(outcome, Failure):
            raise ValueError("durable daily-limit exact contract is absent from current registry")
        try:
            policy = rules.policy_for(date, now)
            economic = rules.rule_for(outcome.target, date, now)
        except ValueError as error:
            raise ValueError("durable daily-limit authority lacks dated coverage") from error
        if policy.content_sha256 != fact["policy_sha256"] or economic.content_sha256 != fact["economic_sha256"]:
            raise ValueError("durable daily-limit authority differs from reviewed dated history")
    for row in (*lots, *pending):
        outcome = registry.resolve(row["instrument"], now)
        if isinstance(outcome, Failure):
            raise ValueError("durable OPEN exact contract is absent from current registry")
        accepted = RecordedAt.from_datetime(row["accepted_at"])
        if "trading_date" in row:
            accepted_date = TradingDate(row["trading_date"])
        else:
            accepted_local = ShanghaiTimestamp.from_iso(
                accepted.value.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
            )
            resolution = TradingDateService(calendar).resolve(outcome.target.variety, accepted_local, now)
            if isinstance(resolution, Failure):
                raise ValueError("durable pending OPEN lacks visible accepted trading date")
            accepted_date = resolution.trading_date
        economic = rules.rule_for(outcome.target, accepted_date, now)
        if economic.offset_rules.open_allowed:
            continue
        grant = rules.open_grant_for(outcome.target, accepted)
        matching_facts = tuple(
            fact
            for fact in facts
            if fact["instrument"] == row["instrument"] and fact["trading_date"] == accepted_date.value
        )
        if grant is None or len(matching_facts) != 1:
            raise ValueError("durable local simulation OPEN grant is absent from reviewed history")
        fact = matching_facts[0]
        identity = (
            f"{row['instrument']}:{accepted_date}:{economic.content_sha256}:"
            f"{fact['policy_sha256']}:{fact['fact_sha256']}:simulation-open:{grant.content_sha256}"
        )
        if row["rule_id"] != EntityId.deterministic("contract_rule", identity).value:
            raise ValueError("durable OPEN rule differs from reviewed simulation grant")
    if not exposed:
        return
    if not exposed.issubset(anchored):
        raise ValueError("active exposure differs from durable daily-limit authority")
    for row in (*lots, *pending):
        outcome = registry.resolve(row["instrument"], now)
        if isinstance(outcome, Failure):
            raise ValueError("durable exact contract is absent from current registry")
        history = [reviewed[fact["economic_sha256"]] for fact in facts if fact["instrument"] == row["instrument"]]
        horizon = max(rule.last_trading_date.value for rule in history)
        service = TradingDateService(calendar)
        local_now = ShanghaiTimestamp.from_iso(now.value.astimezone(ZoneInfo("Asia/Shanghai")).isoformat())
        active = service.resolve(outcome.target.variety, local_now, now)
        if not isinstance(active, Failure):
            day = active.trading_date.value
        else:
            future = sorted(
                {
                    schedule.trading_date.value
                    for schedule in calendar.schedules
                    if schedule.variety == outcome.target.variety
                    and schedule.trading_date.value >= local_now.value.date()
                    and schedule.provenance.is_visible_at(now)
                    and any(
                        resolved.schedule == schedule
                        for session in schedule.sessions
                        for phase in session.phases
                        if phase.phase is SessionPhase.CONTINUOUS
                        for resolved in (service.resolve(outcome.target.variety, phase.starts_at, now),)
                        if not isinstance(resolved, Failure)
                    )
                }
            )
            if not future:
                raise ValueError("no visible active future session for durable exposure")
            day = future[0]
        if day > horizon:
            raise ValueError("durable exposure passed reviewed last trading date")
        visible_sessions = sorted(
            {
                schedule.trading_date.value
                for schedule in calendar.schedules
                if schedule.variety == outcome.target.variety
                and schedule.trading_date.value > day
                and schedule.provenance.is_visible_at(now)
                and any(
                    resolved.schedule == schedule and resolved.trading_date == schedule.trading_date
                    for session in schedule.sessions
                    for phase in session.phases
                    if phase.phase is SessionPhase.CONTINUOUS
                    for resolved in (service.resolve(outcome.target.variety, phase.starts_at, now),)
                    if not isinstance(resolved, Failure)
                )
            }
        )
        if not visible_sessions:
            raise ValueError("durable exposure lacks a visible next trading session")
        next_day = visible_sessions[0]
        gap = day + timedelta(days=1)
        while gap < next_day:
            if gap.weekday() < 5 and not any(
                closure.exchange == outcome.target.variety.exchange
                and closure.calendar_date == gap
                and closure.provenance.is_visible_at(now)
                for closure in calendar.closures
            ):
                raise ValueError("durable exposure has an unproven calendar gap")
            gap += timedelta(days=1)
        for protected_day in (day, next_day):
            try:
                current = rules.rule_for(outcome.target, TradingDate(protected_day), now)
            except ValueError as error:
                raise ValueError("durable exposure lacks reviewed active and next-session authority") from error
            if (
                current.last_trading_date.value < protected_day
                or not current.offset_rules.close_allowed
                or not current.offset_rules.close_today_allowed
                or current.multiplier.amount != row["multiplier"]
            ):
                raise ValueError("durable exposure lacks active and next-session close authority")


def recovery_blocked_scopes(
    engine: Engine,
    rules: DynamicRuleRelease,
    registry,
    calendar,
    now: RecordedAt,
    exposed_contracts: tuple[str, ...],
    candidate_contracts: tuple[str, ...] = (),
) -> frozenset[str]:
    blocked: set[str] = set()
    for instrument in sorted(set(exposed_contracts) | set(candidate_contracts)):
        try:
            validate_recovered_dynamic_authority(engine, rules, registry, calendar, now, frozenset((instrument,)))
        except ValueError:
            blocked.add(_scope(instrument))
            print(f"grok-simulation: {instrument} recovery authority unavailable", file=sys.stderr)
    return frozenset(blocked)


def metadata_with_reconnect(symbol: str, account: str, password: str):
    """Retry transient provider startup failures with a finite delay budget."""
    for attempt, delay in enumerate((1.0, 2.0, 5.0)):
        try:
            return read_tq_contract_metadata(
                # Identity bootstrap may use the last published contract metadata
                # while the market is closed. Execution capture remains fresh/Q4 gated.
                symbol,
                timeout_seconds=15,
                max_age_seconds=604800,
                account=account,
                password=password,
            )
        except TqQuoteError:
            if attempt == 2:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable")


def owner_constitution() -> RiskConstitution:
    config = {
        "version": "1",
        "maximum_single_loss": "1000",
        "maximum_margin": "1000000",
        "maximum_quantity": "1",
        "maximum_daily_drawdown": "10000",
    }
    return RiskConstitution(
        "grok-persistent-simulation-v1",
        1,
        canonical_sha256(config),
        Decimal("1000"),
        Decimal("1000000"),
        Decimal("1"),
        Decimal("0.20"),
        max_daily_drawdown=Decimal("10000"),
    )


class ProtectedCapture:
    """Refresh exact-contract subscriptions from durable exposure each cycle."""

    def __init__(self, engine: Engine, source: TqCaptureSource, configured: tuple[str, ...]) -> None:
        self.engine, self.source, self.configured = engine, source, configured

    def __call__(self):
        self.source.symbols = subscribed_symbols(self.configured, durable_exposure(self.engine))
        return self.source()

    @property
    def failed_symbols(self):
        return self.source.failed_symbols

    @property
    def snapshot_symbols(self):
        return self.source.snapshot_symbols

    def close(self) -> None:
        self.source.close()


def source_replacement_provider(runtime, installed_config, grants):
    """Bind this instance's accepted immutable config, never reread later disk state."""
    frozen_config = deepcopy(installed_config)

    def context(symbol):
        return {
            **runtime.source_replacement_context(symbol),
            "installed_runtime": deepcopy(frozen_config),
            "grants": grants,
        }

    return context


def main() -> int:
    args = parser().parse_args()
    if not args.database_url:
        raise SystemExit("FAO_DATABASE_URL or --database-url is required")
    engine = create_engine(args.database_url)
    with engine.begin() as connection:
        initialized = connection.execute(
            text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_account WHERE singleton)")
        )
        pending_init = connection.execute(
            text("""SELECT EXISTS(SELECT 1 FROM fao.grok_operator_command
            WHERE command='account.init' AND status='PENDING')""")
        )
        if not initialized.scalar_one() and not pending_init.scalar_one():
            raise SystemExit("fixed account requires an explicit operator account init command")
    symbols = subscribed_symbols(tuple(args.symbols), durable_exposure(engine))
    # The source-grant and fixed account checks precede any network session.
    grants = load_tq_source_use_grants(args.grant_file)
    now = RecordedAt.from_datetime(datetime.now(UTC))
    template = json.loads(args.calendar_template.read_text(encoding="utf-8"))
    if not isinstance(template, dict):
        raise SystemExit("calendar template must be an object")
    account, password = load_tq_credentials(args.credentials_file)
    startup = select_startup_candidates(symbols, grants, now, account, password, args.rule_file, template)
    candidates = startup.candidates
    if not candidates:
        record_startup_outages(engine, tuple(symbol for symbol, _ in startup.failed), now)
        raise SystemExit("no symbol has complete grant, metadata, reviewed rule, and calendar authority")
    for symbol, reason in startup.failed:
        print(f"grok-simulation: {symbol} startup unavailable ({reason})", file=sys.stderr)
    registry = build_tq_instrument_registry(candidates)
    now = RecordedAt.from_datetime(datetime.now(UTC))
    admitted = capture_symbol_candidates(startup)

    def rule_loader(as_of: RecordedAt):
        return _load_scoped_rules(args.rule_file, registry, candidates, as_of)

    def symbol_rule_loader(symbol: str, as_of: RecordedAt):
        return _load_scoped_rules(args.rule_file, registry, (admitted[symbol],), as_of)

    def daily_limit_lookup(instrument: str, trading_date: TradingDate) -> DailyPriceLimitFact | None:
        with engine.connect() as connection:
            params = {"instrument": instrument, "date": trading_date.value}
            if connection.execute(
                text("""SELECT EXISTS(SELECT 1 FROM fao.grok_daily_price_limit_conflict
                WHERE instrument=:instrument AND trading_date=:date)"""),
                params,
            ).scalar_one():
                raise ValueError("durable daily limit conflict prevents this contract's Q4")
            row = (
                connection.execute(
                    text("""SELECT * FROM fao.grok_daily_price_limit
                WHERE instrument=:instrument AND trading_date=:date"""),
                    params,
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        fact = DailyPriceLimitFact.freeze(
            instrument=row["instrument"],
            trading_date=TradingDate(row["trading_date"]),
            lower=row["lower_limit"],
            upper=row["upper_limit"],
            source_time=RecordedAt.from_datetime(row["source_time"]),
            acquired_at=RecordedAt.from_datetime(row["acquired_at"]),
            source_quote_sha256=row["source_quote_sha256"],
            source_ref=row["source_ref"],
            policy_sha256=row["policy_sha256"],
            economic_sha256=row["economic_sha256"],
        )
        if fact.content_sha256 != row["fact_sha256"]:
            raise ValueError("durable daily limit fact failed content validation")
        return fact

    def record_daily_limit_conflict(accepted: DailyPriceLimitFact, rejected: DailyPriceLimitFact) -> None:
        with engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO fao.grok_daily_price_limit_conflict
                (instrument,trading_date,accepted_fact_sha256,rejected_fact_sha256,rejected_snapshot_id,detected_at)
                VALUES (:instrument,:date,:accepted,:rejected,NULL,:now)
                ON CONFLICT (instrument,trading_date,rejected_fact_sha256) DO NOTHING"""),
                {
                    "instrument": accepted.instrument,
                    "date": accepted.trading_date.value,
                    "accepted": accepted.content_sha256,
                    "rejected": rejected.content_sha256,
                    "now": datetime.now(UTC),
                },
            )
            connection.execute(
                text("""UPDATE fao.grok_simulation_order SET status='CANCELLED'
                WHERE instrument=:instrument AND source_ref='local-simulation:grok-002'
                AND status IN ('WORKING','PARTIALLY_FILLED')"""),
                {"instrument": accepted.instrument},
            )

    rules = rule_loader(now)
    exposed_contracts = durable_exposure(engine)
    blocked_scopes: set[str] = set()
    if not isinstance(rules, DynamicRuleRelease) and exposed_contracts:
        with engine.connect() as connection:
            dynamic_exposure = (
                connection.execute(
                    text("""SELECT DISTINCT instrument FROM fao.grok_daily_price_limit
                WHERE instrument = ANY(:instruments)"""),
                    {"instruments": list(exposed_contracts)},
                )
                .scalars()
                .all()
            )
        blocked_scopes.update(_scope(instrument) for instrument in dynamic_exposure)

    def calendar_provider(as_of: RecordedAt):
        healthy_scopes = frozenset(_scope(candidate.requested_symbol) for candidate in candidates)
        rolled = roll_simulation_calendar(_scoped_calendar_template(template, healthy_scopes), now=as_of.value)
        args.calendar_output.parent.mkdir(parents=True, exist_ok=True)
        temp = args.calendar_output.with_suffix(args.calendar_output.suffix + ".tmp")
        temp.write_text(json.dumps(rolled, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(temp, args.calendar_output)
        return load_tq_trading_calendar(args.calendar_output, instrument_registry=registry, as_of=as_of)

    def symbol_calendar_provider(symbol: str, as_of: RecordedAt):
        rolled = roll_simulation_calendar(
            _scoped_calendar_template(template, frozenset((_scope(symbol),))), now=as_of.value
        )
        with _temporary_json(rolled) as path:
            return load_tq_trading_calendar(path, instrument_registry=registry, as_of=as_of)

    if isinstance(rules, DynamicRuleRelease):
        calendar = calendar_provider(now)
        blocked_scopes.update(
            recovery_blocked_scopes(
                engine,
                rules,
                registry,
                calendar,
                now,
                exposed_contracts,
                tuple(candidate.actual_contract.upper() for candidate in candidates),
            )
        )
    startup_outages = tuple(symbol for symbol, _ in startup.failed) + tuple(
        symbol for symbol in symbols if _scope(symbol) in blocked_scopes
    )

    quality = MarketQualityPolicy(
        EntityId.deterministic("market_quality_policy", "grok-persistent-simulation-v1"),
        1,
        tuple(
            PurposeFreshnessPolicy(purpose, timedelta(seconds=30), (SessionPhase.CONTINUOUS,))
            for purpose in SnapshotPurpose
        ),
        timedelta(minutes=1),
        Decimal("0.50"),
    )
    source = TqCaptureSource(
        symbols=symbols,
        registry=registry,
        grants=grants,
        rule_registry=rules,
        rule_loader=rule_loader,
        daily_limit_lookup=daily_limit_lookup,
        daily_limit_conflict_handler=record_daily_limit_conflict,
        blocked_scopes=frozenset(blocked_scopes),
        blocked_symbols=frozenset(symbol for symbol, _ in startup.failed),
        symbol_contracts={symbol: candidate.actual_contract.upper() for symbol, candidate in admitted.items()},
        symbol_rule_loader=symbol_rule_loader,
        symbol_calendar_provider=symbol_calendar_provider,
        calendar_provider=calendar_provider,
        quality_policy=quality,
        root=args.root,
        account=account,
        password=password,
        duration_seconds=args.duration_seconds,
    )
    stopping = Event()
    signal.signal(signal.SIGTERM, lambda _signal, _frame: stopping.set())
    signal.signal(signal.SIGINT, lambda _signal, _frame: stopping.set())
    try:
        operator = OperatorProcessor(constitution=owner_constitution())
        runtime = SimulationRuntime(
            engine, capture=ProtectedCapture(engine, source, tuple(args.symbols)), operator=operator
        )
        operator.snapshot_provider = runtime.current_snapshot
        operator.snapshot_resolver = runtime.snapshot_for_id
        source.poll_operator = runtime.poll_operator_commands
        source.symbol_failure_handler = runtime.capture_symbol_failed
        if args.internal_config is not None:
            from futures_agent_os.adapters.internal_deployment import installed_scheduler, fail_closed_internal_startup

            try:
                accepted_config_bytes = args.internal_config.read_bytes()
                accepted_config = json.loads(accepted_config_bytes)
                internal = installed_scheduler(
                    engine, args.internal_config, runtime.snapshot_for_instrument, owner_constitution()
                )
                if args.internal_config.read_bytes() != accepted_config_bytes:
                    raise ValueError("installed config changed during runtime startup")
                operator.source_replacement_context_provider = source_replacement_provider(
                    runtime, accepted_config, source.grants
                )
                internal.start(stopping)
            except Exception as error:
                # Only cognition is degraded. Capture, hard protection and the
                # canonical operator remain on the existing independent owner.
                print(json.dumps(fail_closed_internal_startup(engine, error)), flush=True)
        runtime.run(stop=stopping, startup_outages=startup_outages)
    finally:
        source.close()
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
