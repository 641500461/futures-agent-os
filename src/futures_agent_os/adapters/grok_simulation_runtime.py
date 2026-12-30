"""Single-instance local simulation loop over admitted, certified TqSdk quotes.

The service owns no proposal or order route. A fixed account must already
exist; business facts and the consumed quote cursor remain owned by
``PersistentSimulation`` in one PostgreSQL transaction.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
import sys
import time
from threading import Event
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, text
from futures_agent_os.accounting_settlement.persistent_simulation import (
    ContinuousSimulationState,
    DailyPriceLimitConflict,
    PersistentSimulation,
)
from futures_agent_os.decision import Fill
from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    ContractRuleResolver,
    DailyPriceLimitFact,
    DynamicPriceLimitContext,
    contract_rule_content_sha256,
    DataQualityLevel,
    Instrument,
    InstrumentRegistry,
    MarketQualityPolicy,
    MarketSnapshot,
    SnapshotPurpose,
    TradingCalendar,
    TradingDateService,
)
from futures_agent_os.shared_kernel import Failure, RecordedAt, ShanghaiTimestamp, TradingDate, canonical_sha256

from .tqsdk_quote_capture import CapturedTqQuoteWindow, DatedRuleSelection, capture_tq_quote_windows
from .tqsdk_dynamic_rule_release import DynamicRuleRelease
from .grok_operator import OperatorProcessor
from .tqsdk_quote_quality import assemble_tq_market_snapshot
from .tqsdk_quotes import TqQuoteFact, _QuoteApi, _QuoteRef, _identity, _sdk_api
from .tqsdk_use_admission import TqSourceUseGrant, TqUse

_LOCK_KEY = 78307938003


class SimulationServiceAlreadyRunning(RuntimeError):
    """A second service instance cannot own the fixed simulation account."""


class OperatorPollError(RuntimeError):
    """The command inbox failed and requires service supervision."""


@dataclass(frozen=True, slots=True)
class SimulationRecovery:
    account: ContinuousSimulationState
    protected_lots: int
    pending_orders: int


def consume_approved_snapshot(engine: Engine, snapshot: MarketSnapshot, now: RecordedAt) -> tuple[Fill, ...]:
    """Consume one Q4 execution snapshot with the P1 atomic cursor/fill owner."""
    _require_approved(snapshot)
    with engine.begin() as connection:
        return PersistentSimulation().consume_snapshot(connection, snapshot, now)


def _require_approved(snapshot: MarketSnapshot) -> None:
    if not isinstance(snapshot, MarketSnapshot):
        raise TypeError("service requires a typed MarketSnapshot")
    if snapshot.dataset_manifest.quality.level is not DataQualityLevel.Q4_EXECUTION:
        raise ValueError("service requires certified Q4 execution data")
    if snapshot.intended_purpose is not SnapshotPurpose.EXECUTION:
        raise ValueError("service requires an execution-purpose snapshot")
    failure = snapshot.eligible_for(SnapshotPurpose.EXECUTION)
    if failure is not None:
        raise ValueError(f"service snapshot failed deterministic gates: {failure.message}")


class SimulationRuntime:
    """Bounded injectable loop; ``max_cycles=None`` runs until stop is set."""

    def __init__(
        self,
        engine: Engine,
        capture: Callable[[], tuple[MarketSnapshot, ...]],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        reconnect_delays: tuple[float, ...] = (1.0, 2.0, 5.0, 10.0, 30.0),
        operator: OperatorProcessor | None = None,
    ) -> None:
        if not reconnect_delays or any(delay <= 0 or delay > 300 for delay in reconnect_delays):
            raise ValueError("reconnect delays must be positive and finite")
        self.engine = engine
        self.capture = capture
        self.clock = clock
        self.sleep = sleep
        self.reconnect_delays = reconnect_delays
        self.simulation = PersistentSimulation()
        self.operator = operator
        self._source_started_at: datetime | None = None
        self._consumed_source_snapshots: dict[str, MarketSnapshot] = {}
        self._live_snapshot: MarketSnapshot | None = None
        self._live_snapshots: dict[str, MarketSnapshot] = {}

    def _revoke_consumed_source(self, symbol: str | None) -> None:
        if symbol is None:
            self._consumed_source_snapshots.clear()
            return
        family = _identity(symbol)[:2]
        self._consumed_source_snapshots = {
            alias: snapshot
            for alias, snapshot in self._consumed_source_snapshots.items()
            if _identity(snapshot.rule_resolution.rule.instrument.reference_id)[:2] != family
        }

    def source_replacement_context(self, symbol: str) -> dict[str, Any]:
        """Current instance and committed consumed source facts, never a caller quote."""
        failed = getattr(self.capture, "failed_symbols", ())
        return {
            "configured_symbols": tuple(getattr(self.capture, "configured", ())),
            "started_at": self._source_started_at,
            "snapshot": None if symbol in failed else self._consumed_source_snapshots.get(symbol),
        }

    def current_snapshot(self) -> MarketSnapshot | None:
        return self._live_snapshot

    def snapshot_for_instrument(self, instrument: str, as_of: RecordedAt) -> MarketSnapshot | None:
        """Exact contract current Q4, independent of last interleaved symbol."""
        candidates = tuple(self._live_snapshots.values())
        exact = [
            snapshot
            for snapshot in candidates
            if snapshot.rule_resolution.rule.instrument.reference_id == instrument
            and snapshot.as_of.value <= as_of.value
        ]
        return max(exact, key=lambda snapshot: snapshot.as_of.value, default=None)

    def snapshot_for_id(self, snapshot_id: str) -> MarketSnapshot | None:
        return self._live_snapshots.get(snapshot_id)

    def poll_operator_commands(self) -> None:
        """Poll the inbox during bounded source waits without a second writer."""
        try:
            self._process_operator()
        except Exception:
            raise OperatorPollError("operator inbox polling failed") from None

    def capture_symbol_failed(self, symbol: str) -> None:
        """Revoke a failed symbol before another symbol can poll the inbox."""
        try:
            family = _identity(symbol)[:2]
            self._live_snapshots = {
                key: snapshot
                for key, snapshot in self._live_snapshots.items()
                if _identity(snapshot.rule_resolution.rule.instrument.reference_id)[:2] != family
            }
            self._consumed_source_snapshots = {
                alias: snapshot
                for alias, snapshot in self._consumed_source_snapshots.items()
                if _identity(snapshot.rule_resolution.rule.instrument.reference_id)[:2] != family
            }
            if (
                self._live_snapshot is not None
                and _identity(self._live_snapshot.rule_resolution.rule.instrument.reference_id)[:2] == family
            ):
                self._live_snapshot = None
            self._mark_outage("CAPTURE_UNAVAILABLE", symbol)
        except Exception:
            raise OperatorPollError("failed-symbol revocation could not be persisted") from None

    def recover(self, connection: Connection) -> SimulationRecovery:
        """Validate persisted cash, ledger, orders and exact-contract protection."""
        account = self.simulation.state(connection)
        protected = connection.execute(
            text("""SELECT count(*) FROM fao.grok_simulation_lot
                WHERE account_id=:account AND stop_price>0"""),
            {"account": account.account_id.value},
        ).scalar_one()
        total = connection.execute(
            text("SELECT count(*) FROM fao.grok_simulation_lot WHERE account_id=:account"),
            {"account": account.account_id.value},
        ).scalar_one()
        if protected != total:
            raise ValueError("existing simulation position lacks durable protection")
        return SimulationRecovery(account, protected, account.pending_orders)

    def run(
        self,
        *,
        max_cycles: int | None = None,
        stop: Event | None = None,
        startup_outages: tuple[str, ...] = (),
    ) -> SimulationRecovery:
        if max_cycles is not None and max_cycles < 1:
            raise ValueError("max_cycles must be positive")
        stopper = stop if stop is not None else Event()
        with self.engine.connect() as lock_connection:
            if not lock_connection.execute(text("SELECT pg_try_advisory_lock(:key)"), {"key": _LOCK_KEY}).scalar_one():
                raise SimulationServiceAlreadyRunning("fixed simulation service already running")
            try:
                with self.engine.begin() as connection:
                    if self.operator is not None:
                        self._process_operator_in_transaction(connection, self.clock())
                    recovered = self.recover(connection)
                    self._source_started_at = self._now().value
                    self._start(connection, RecordedAt.from_datetime(self._source_started_at))
                    for symbol in dict.fromkeys(startup_outages):
                        self._open_outage(connection, self._now(), "CAPTURE_UNAVAILABLE", symbol)
                failures = 0
                cycles = 0
                while not stopper.is_set() and (max_cycles is None or cycles < max_cycles):
                    cycles += 1
                    try:
                        snapshots = self.capture()
                    except OperatorPollError:
                        raise
                    except Exception:
                        self._live_snapshot = None
                        self._live_snapshots.clear()
                        # Provider exceptions are not exposed to stored state or logs.
                        failed_symbols = getattr(self.capture, "failed_symbols", ())
                        if failed_symbols:
                            for symbol in failed_symbols:
                                self._revoke_consumed_source(symbol)
                                self._mark_outage("CAPTURE_UNAVAILABLE", symbol)
                        else:
                            self._revoke_consumed_source(None)
                            self._mark_outage("CAPTURE_UNAVAILABLE")
                        self._process_operator()
                        failures += 1
                        self._delay(failures, stopper)
                        continue
                    if stopper.is_set():
                        break
                    for symbol in getattr(self.capture, "failed_symbols", ()):
                        self._revoke_consumed_source(symbol)
                        self._live_snapshot = None
                        self._live_snapshots.clear()
                        self._mark_outage("CAPTURE_UNAVAILABLE", symbol)
                    if not snapshots:
                        self._revoke_consumed_source(None)
                        self._live_snapshot = None
                        self._live_snapshots.clear()
                        self._mark_outage("NO_QUALIFIED_SNAPSHOT")
                        self._process_operator()
                        failures += 1
                        self._delay(failures, stopper)
                        continue
                    failures = 0
                    for snapshot in snapshots:
                        committed_source: str | None = None
                        if stopper.is_set():
                            break
                        try:
                            _require_approved(snapshot)
                        except TypeError, ValueError:
                            if isinstance(snapshot, MarketSnapshot):
                                self._forget_snapshot_family(snapshot)
                                snapshot_symbol = getattr(self.capture, "snapshot_symbols", {}).get(
                                    snapshot.snapshot_id.value
                                )
                            else:
                                self._revoke_consumed_source(None)
                                self._live_snapshot = None
                                self._live_snapshots.clear()
                                snapshot_symbol = None
                            self._mark_outage("NO_QUALIFIED_SNAPSHOT", snapshot_symbol)
                            continue
                        with self.engine.begin() as connection:
                            now = self._now()
                            self._process_operator_in_transaction(connection, now.value)
                            if stopper.is_set():
                                break
                            previously_consumed = connection.execute(
                                text("""SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_market_event
                                    WHERE snapshot_id=:snapshot)"""),
                                {"snapshot": snapshot.snapshot_id.value},
                            ).scalar_one()
                            try:
                                fills = self.simulation.consume_snapshot(connection, snapshot, now)
                            except DailyPriceLimitConflict as error:
                                self.simulation.record_daily_limit_conflict(connection, error, now)
                                self._forget_snapshot_family(snapshot)
                                snapshot_symbol = getattr(self.capture, "snapshot_symbols", {}).get(
                                    snapshot.snapshot_id.value
                                )
                                self._open_outage(connection, now, "CAPTURE_UNAVAILABLE", snapshot_symbol)
                                self._heartbeat(connection, now)
                                continue
                            if self.operator is not None and fills:
                                self.operator.publish_fill_tasks(connection, fills, now.value)
                            market_status = connection.execute(
                                text("SELECT status FROM fao.grok_simulation_market_event WHERE snapshot_id=:snapshot"),
                                {"snapshot": snapshot.snapshot_id.value},
                            ).scalar_one_or_none()
                            # An old replay or a stale/out-of-order quote is
                            # never evidence that a disconnected feed recovered.
                            if (
                                not previously_consumed
                                and market_status == "CONSUMED"
                                and (now.value - snapshot.as_of.value).total_seconds() <= 30
                            ):
                                if self.operator is not None:
                                    self.operator.publish_context(connection, snapshot, now.value)
                                    self._live_snapshot = snapshot
                                    self._remember_snapshot(snapshot, now)
                                snapshot_symbol = getattr(self.capture, "snapshot_symbols", {}).get(
                                    snapshot.snapshot_id.value
                                )
                                self._recovered_quote(connection, snapshot, now, snapshot_symbol)
                                committed_source = snapshot_symbol
                            elif (
                                previously_consumed
                                and market_status == "CONSUMED"
                                and (now.value - snapshot.as_of.value).total_seconds() <= 30
                            ):
                                # Capture may report the same quote again while waiting for
                                # a price update. Keep its already-qualified typed snapshot
                                # available for a Bot proposal until the freshness window ends.
                                self._live_snapshots = {
                                    key: value
                                    for key, value in self._live_snapshots.items()
                                    if (now.value - value.as_of.value).total_seconds() <= 30
                                }
                                if (
                                    self._live_snapshot is not None
                                    and str(self._live_snapshot.snapshot_id) not in self._live_snapshots
                                ):
                                    self._live_snapshot = None
                            else:
                                self._forget_snapshot_family(snapshot)
                                snapshot_symbol = getattr(self.capture, "snapshot_symbols", {}).get(
                                    snapshot.snapshot_id.value
                                )
                                self._open_outage(connection, now, "NO_QUALIFIED_SNAPSHOT", snapshot_symbol)
                            self._heartbeat(connection, now)
                            if self.operator is not None and self._live_snapshot is snapshot:
                                self._process_operator_in_transaction(connection, now.value)
                        # Publish alias provenance only after the owner transaction
                        # has committed. SQL verification also rejects old epochs.
                        if committed_source is not None:
                            self._consumed_source_snapshots = {
                                symbol: value
                                for symbol, value in self._consumed_source_snapshots.items()
                                if (now.value - value.as_of.value).total_seconds() <= 30
                            }
                            self._consumed_source_snapshots[committed_source] = snapshot
                    if stopper.is_set():
                        break
                    self._process_operator()
                return recovered
            finally:
                try:
                    with self.engine.begin() as connection:
                        connection.execute(
                            text("""UPDATE fao.grok_simulation_service
                                SET status='STOPPED',heartbeat_at=:now,updated_at=:now WHERE singleton"""),
                            {"now": self._now().value},
                        )
                finally:
                    close = getattr(self.capture, "close", None)
                    try:
                        if callable(close):
                            close()
                    finally:
                        lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_KEY})

    def _now(self) -> RecordedAt:
        return RecordedAt.from_datetime(self.clock())

    def _remember_snapshot(self, snapshot: MarketSnapshot, now: RecordedAt) -> None:
        self._live_snapshots = {
            key: value
            for key, value in self._live_snapshots.items()
            if (now.value - value.as_of.value).total_seconds() <= 30
        }
        self._live_snapshots[str(snapshot.snapshot_id)] = snapshot

    def _forget_snapshot_family(self, snapshot: MarketSnapshot) -> None:
        instrument = snapshot.rule_resolution.rule.instrument.reference_id
        self._revoke_consumed_source(instrument)
        family = _identity(instrument)[:2]
        if (
            self._live_snapshot is not None
            and _identity(self._live_snapshot.rule_resolution.rule.instrument.reference_id)[:2] == family
        ):
            self._live_snapshot = None
        self._live_snapshots = {
            key: value
            for key, value in self._live_snapshots.items()
            if _identity(value.rule_resolution.rule.instrument.reference_id)[:2] != family
        }

    def _process_operator(self) -> None:
        if self.operator is not None:
            with self.engine.begin() as connection:
                self._process_operator_in_transaction(connection, self.clock())

    def _process_operator_in_transaction(self, connection: Connection, now: datetime) -> None:
        if self.operator is None:
            return
        while self.operator.process_pending(connection, now=now, limit=1000) == 1000:
            # A pause behind an older command batch must take effect before
            # the next market event can advance an opening order.
            pass
        try:
            with connection.begin_nested():
                self.operator.publish_scheduled_work(connection, now)
        except Exception:
            # Report scheduling must never stop quote consumption or protection;
            # the next throttled check retries from the same durable cutoff.
            print("grok-simulation: daily report scheduling failed; will retry", file=sys.stderr)
        if self.operator.paused(connection):
            # Pause blocks new exposure, including an accepted opening order
            # that has not yet filled. Existing lots keep their stop protection.
            connection.execute(
                text("""UPDATE fao.grok_simulation_order SET status='CANCELLED'
                    WHERE source_ref='local-simulation:grok-002'
                    AND status IN ('WORKING','PARTIALLY_FILLED')""")
            )
        # Acknowledgement is committed with the owner's command processing and
        # cancellation. The controller never bootouts a running owner before it.
        connection.execute(
            text("""UPDATE fao.grok_operator_control
                SET stop_ack_token=stop_token,stop_ack_at=clock_timestamp()
                WHERE singleton AND stop_token IS NOT NULL AND stop_ack_token IS DISTINCT FROM stop_token""")
        )

    def _delay(self, failures: int, stop: Event) -> None:
        if not stop.is_set():
            self.sleep(self.reconnect_delays[min(failures - 1, len(self.reconnect_delays) - 1)])

    @staticmethod
    def _start(connection: Connection, now: RecordedAt) -> None:
        previous = connection.execute(
            text("SELECT heartbeat_at FROM fao.grok_simulation_service WHERE singleton FOR UPDATE")
        ).scalar_one_or_none()
        if previous is not None:
            # Resume an outage opened by a prior capture failure, or record
            # the process gap beginning at the last durable heartbeat.
            has_open = connection.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_outage WHERE ended_at IS NULL AND symbol IS NULL)"
                )
            ).scalar_one()
            if not has_open and previous < now.value:
                connection.execute(
                    text("""INSERT INTO fao.grok_simulation_outage(started_at,reason)
                        VALUES (:started,'SERVICE_RESTART_GAP')"""),
                    {"started": previous},
                )
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_service
                (singleton,status,started_at,heartbeat_at,updated_at)
                VALUES (TRUE,'RECOVERING',:now,:now,:now)
                ON CONFLICT (singleton) DO UPDATE SET status='RECOVERING',started_at=:now,
                    heartbeat_at=:now,updated_at=:now"""),
            {"now": now.value},
        )

    def _mark_outage(self, reason: str, symbol: str | None = None) -> None:
        with self.engine.begin() as connection:
            now = self._now()
            self._open_outage(connection, now, reason, symbol)
            self._heartbeat(connection, now)

    @staticmethod
    def _open_outage(connection: Connection, now: RecordedAt, reason: str, symbol: str | None = None) -> None:
        has_open = connection.execute(
            text("""SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_outage
                WHERE ended_at IS NULL AND symbol IS NOT DISTINCT FROM :symbol)"""),
            {"symbol": symbol},
        ).scalar_one()
        if not has_open:
            connection.execute(
                text("""INSERT INTO fao.grok_simulation_outage(started_at,symbol,reason)
                    VALUES (:now,:symbol,:reason)"""),
                {"now": now.value, "symbol": symbol, "reason": reason},
            )
        connection.execute(text("UPDATE fao.grok_simulation_service SET status='RECOVERING' WHERE singleton"))

    @staticmethod
    def _recovered_quote(
        connection: Connection, snapshot: MarketSnapshot, now: RecordedAt, symbol: str | None = None
    ) -> None:
        connection.execute(
            text("""UPDATE fao.grok_simulation_outage SET ended_at=:now,recovered_snapshot_id=:snapshot
                WHERE ended_at IS NULL AND (symbol IS NULL OR symbol=:symbol)"""),
            {"now": now.value, "snapshot": snapshot.snapshot_id.value, "symbol": symbol},
        )
        open_outage = connection.execute(
            text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_outage WHERE ended_at IS NULL)")
        ).scalar_one()
        connection.execute(
            text("""UPDATE fao.grok_simulation_service SET status=:status,
                last_quote_at=:quote,last_snapshot_id=:snapshot WHERE singleton"""),
            {
                "status": "RECOVERING" if open_outage else "RUNNING",
                "quote": snapshot.as_of.value,
                "snapshot": snapshot.snapshot_id.value,
            },
        )

    @staticmethod
    def _heartbeat(connection: Connection, now: RecordedAt) -> None:
        connection.execute(
            text("""UPDATE fao.grok_simulation_service
                SET heartbeat_at=:now,updated_at=:now WHERE singleton"""),
            {"now": now.value},
        )


class _RetainedApi:
    def __init__(self, api: _QuoteApi) -> None:
        self.api = api

    def get_quote(self, symbol: str) -> _QuoteRef:
        return self.api.get_quote(symbol)

    def wait_update(self, deadline: float) -> bool:
        return self.api.wait_update(deadline=deadline)

    def close(self) -> None:
        # The bounded capture owns a wrapper; the service owns the session.
        pass


def _validate_dynamic_policy_roll(
    previous: DynamicRuleRelease, updated: DynamicRuleRelease, *, contract: str | None = None
) -> None:
    """A policy renewal must retain every earlier immutable policy authority."""
    old = {
        policy.content_sha256: policy
        for policy in (previous.policy, *previous.historical_policies, *previous.future_policies)
    }
    new = {
        policy.content_sha256: policy
        for policy in (updated.policy, *updated.historical_policies, *updated.future_policies)
    }
    if any(new.get(digest) != policy for digest, policy in old.items()):
        raise ValueError("dynamic daily-limit policy rewrote or dropped reviewed history")
    if updated.policy != previous.policy and (
        previous.policy not in updated.historical_policies
        or updated.policy.effective.effective_from.value <= previous.policy.protection_until.value
    ):
        raise ValueError("dynamic daily-limit policy renewal overlaps current authority")
    previous_grants = {
        grant.content_sha256: grant
        for grant in previous.simulation_open_grants
        if contract is None or grant.instrument == contract
    }
    updated_grants = {
        grant.content_sha256: grant
        for grant in updated.simulation_open_grants
        if contract is None or grant.instrument == contract
    }
    if any(updated_grants.get(digest) != grant for digest, grant in previous_grants.items()):
        raise ValueError("local simulation OPEN grant rewrote or dropped reviewed history")


class TqCaptureSource:
    """Retained read-only TqSdk session plus exact Q4/PIT snapshot gates."""

    def __init__(
        self,
        *,
        symbols: tuple[str, ...],
        registry: InstrumentRegistry,
        grants: tuple[TqSourceUseGrant, ...],
        rule_registry: ContractRuleRegistry | DynamicRuleRelease,
        calendar_provider: Callable[[RecordedAt], TradingCalendar],
        quality_policy: MarketQualityPolicy,
        root: Path,
        account: str,
        password: str,
        duration_seconds: int = 15,
        min_samples: int = 3,
        max_samples: int = 100,
        max_age_seconds: int = 120,
        api_factory: Callable[[str, str], _QuoteApi] = _sdk_api,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        rule_loader: Callable[[RecordedAt], ContractRuleRegistry | DynamicRuleRelease] | None = None,
        daily_limit_lookup: Callable[[str, TradingDate], DailyPriceLimitFact | None] | None = None,
        daily_limit_conflict_handler: Callable[[DailyPriceLimitFact, DailyPriceLimitFact], None] | None = None,
        blocked_scopes: frozenset[str] = frozenset(),
        blocked_symbols: frozenset[str] = frozenset(),
        symbol_contracts: Mapping[str, str] | None = None,
        symbol_rule_loader: Callable[[str, RecordedAt], ContractRuleRegistry | DynamicRuleRelease] | None = None,
        symbol_calendar_provider: Callable[[str, RecordedAt], TradingCalendar] | None = None,
    ) -> None:
        self.symbols = symbols
        self.registry = registry
        self.grants = grants
        self.rule_registry = rule_registry
        self.calendar_provider = calendar_provider
        self.quality_policy = quality_policy
        self.root = root
        self.account = account
        self.password = password
        self.duration_seconds = duration_seconds
        self.min_samples = min_samples
        self.max_samples = max_samples
        self.max_age_seconds = max_age_seconds
        self.api_factory = api_factory
        self.clock = clock
        self.rule_loader = rule_loader
        self.daily_limit_lookup = daily_limit_lookup
        self.daily_limit_conflict_handler = daily_limit_conflict_handler
        self.blocked_scopes = blocked_scopes
        self.blocked_symbols = blocked_symbols
        self.symbol_contracts = dict(symbol_contracts or {})
        self.symbol_rule_loader = symbol_rule_loader
        self.symbol_calendar_provider = symbol_calendar_provider
        self._startup_rules = rule_registry
        self._symbol_rules: dict[str, ContractRuleRegistry | DynamicRuleRelease] = {}
        self._cycle_daily_facts: dict[tuple[str, TradingDate], DailyPriceLimitFact] = {}
        self._capture_calendar: TradingCalendar | None = None
        self._api: _QuoteApi | None = None
        self.failed_symbols: tuple[str, ...] = ()
        self.snapshot_symbols: dict[object, str] = {}
        self.poll_operator: Callable[[], None] | None = None
        self.symbol_failure_handler: Callable[[str], None] | None = None

    def __call__(self) -> tuple[MarketSnapshot, ...]:
        self.failed_symbols = ()
        self.snapshot_symbols = {}
        self._cycle_daily_facts = {}
        if self.rule_loader is not None and self.symbol_rule_loader is None:
            now = RecordedAt.from_datetime(self.clock())
            updated = self.rule_loader(now)
            if updated.release_version < self.rule_registry.release_version:
                raise ValueError("contract rule release version rolled back")
            if updated.release_version == self.rule_registry.release_version:
                if updated.expected_content_sha256 != self.rule_registry.expected_content_sha256:
                    raise ValueError("contract rule release changed without version increment")
            elif isinstance(updated, ContractRuleRegistry) and isinstance(self.rule_registry, ContractRuleRegistry):
                previous = {rule.rule_id: contract_rule_content_sha256(rule) for rule in self.rule_registry.rules}
                current = {rule.rule_id: contract_rule_content_sha256(rule) for rule in updated.rules}
                if any(current.get(rule_id) != digest for rule_id, digest in previous.items()):
                    raise ValueError("contract rule release rewrote reviewed history")
            elif isinstance(updated, DynamicRuleRelease) and isinstance(self.rule_registry, DynamicRuleRelease):
                dynamic_previous = {rule.content_sha256 for rule in self.rule_registry.rules}
                if not dynamic_previous.issubset({rule.content_sha256 for rule in updated.rules}):
                    raise ValueError("dynamic economic release rewrote reviewed history")
                _validate_dynamic_policy_roll(self.rule_registry, updated)
            else:
                raise ValueError("contract rule regime changed without a service restart")
            self.rule_registry = updated
            self._capture_calendar = self.calendar_provider(now)
        snapshots: list[MarketSnapshot] = []
        failed: list[str] = []
        first_grant_error: ValueError | None = None
        for symbol in self.symbols:
            if symbol in self.blocked_symbols:
                # Startup failures need a new validated service start. Keep
                # another exact subscription in the same variety available.
                failed.append(symbol)
                continue
            exchange, variety, _ = _identity(symbol)
            if f"{exchange.value}.{variety}" in self.blocked_scopes:
                failed.append(symbol)
                if self.symbol_failure_handler is not None:
                    self.symbol_failure_handler(symbol)
                continue
            try:
                self._require_current_grant(symbol)
            except ValueError as error:
                failed.append(symbol)
                if first_grant_error is None:
                    first_grant_error = error
                if self.symbol_failure_handler is not None:
                    self.symbol_failure_handler(symbol)
                continue
            if self.symbol_rule_loader is not None:
                try:
                    now = RecordedAt.from_datetime(self.clock())
                    updated = self.symbol_rule_loader(symbol, now)
                    prior_rules = self._symbol_rules.get(symbol, self._startup_rules)
                    self._validate_symbol_rules(
                        symbol, prior_rules, updated, initial_projection=symbol not in self._symbol_rules
                    )
                    self._capture_calendar = (
                        self.symbol_calendar_provider(symbol, now)
                        if self.symbol_calendar_provider is not None
                        else self.calendar_provider(now)
                    )
                    self._symbol_rules[symbol] = updated
                    self.rule_registry = updated
                except (ValueError, TypeError, OSError, KeyError) as error:
                    # A failed authority refresh cannot silently re-enter a
                    # later cycle without a fresh startup validation.
                    detail = str(error).replace(self.account, "[redacted]")
                    if self.password:
                        detail = detail.replace(self.password, "[redacted]")
                    print(
                        f"grok-simulation: {symbol} authority refresh failed ({type(error).__name__}: {detail[:200]})",
                        file=sys.stderr,
                    )
                    self.blocked_symbols = self.blocked_symbols | frozenset((symbol,))
                    failed.append(symbol)
                    if self.symbol_failure_handler is not None:
                        self.symbol_failure_handler(symbol)
                    continue
            try:
                captured = capture_tq_quote_windows(
                    (symbol,),
                    registry=self.registry,
                    grants=self.grants,
                    rules=(
                        {rule.instrument.reference_id: rule for rule in self.rule_registry.rules}
                        if isinstance(self.rule_registry, ContractRuleRegistry)
                        else {}
                    ),
                    rule_resolver=self._rule_for_fact if self.rule_loader is not None else None,
                    require_exact_quote_limits=isinstance(self.rule_registry, DynamicRuleRelease),
                    root=self.root,
                    duration_seconds=self.duration_seconds,
                    min_samples=self.min_samples,
                    max_samples=self.max_samples,
                    max_age_seconds=self.max_age_seconds,
                    account=self.account,
                    password=self.password,
                    api_factory=self._retained_api,
                    on_poll=self.poll_operator,
                )
                for window in captured.windows:
                    snapshot = self._snapshot_for_window(window)
                    snapshots.append(snapshot)
                    self.snapshot_symbols[snapshot.snapshot_id.value] = symbol
            except OperatorPollError:
                raise
            except Exception as error:
                failed.append(symbol)
                detail = str(error).replace(self.account, "[redacted]")
                if self.password:
                    detail = detail.replace(self.password, "[redacted]")
                print(
                    f"grok-simulation: {symbol} capture failed ({type(error).__name__}: {detail[:200]})",
                    file=sys.stderr,
                )
                self.close()
                if self.symbol_failure_handler is not None:
                    self.symbol_failure_handler(symbol)
                continue
        self.failed_symbols = tuple(failed)
        if not snapshots:
            if first_grant_error is not None:
                raise first_grant_error
            raise RuntimeError("no qualified TqSdk snapshot was captured")
        return tuple(snapshots)

    def _validate_symbol_rules(
        self,
        symbol: str,
        previous: ContractRuleRegistry | DynamicRuleRelease,
        updated: ContractRuleRegistry | DynamicRuleRelease,
        *,
        initial_projection: bool = False,
    ) -> None:
        contract = self.symbol_contracts.get(symbol)
        if contract is None or type(previous) is not type(updated):
            raise ValueError("symbol has no validated exact-contract rule binding")
        if updated.release_version < previous.release_version:
            raise ValueError("contract rule release version rolled back")
        if isinstance(previous, DynamicRuleRelease) and isinstance(updated, DynamicRuleRelease):
            dynamic_old_rules = tuple(rule for rule in previous.rules if rule.instrument.reference_id == contract)
            if not dynamic_old_rules:
                raise ValueError("initial exact-contract rule unavailable")
            _validate_dynamic_policy_roll(previous, updated, contract=contract)
            if (
                initial_projection
                and updated.release_version == previous.release_version
                and (
                    updated.policy != previous.policy
                    or updated.historical_policies != previous.historical_policies
                    or updated.future_policies != previous.future_policies
                    or tuple(grant for grant in updated.simulation_open_grants if grant.instrument == contract)
                    != tuple(grant for grant in previous.simulation_open_grants if grant.instrument == contract)
                )
            ):
                raise ValueError("contract rule release rewrote reviewed history")
            old = {rule.content_sha256 for rule in dynamic_old_rules}
            new = {rule.content_sha256 for rule in updated.rules}
        elif isinstance(previous, ContractRuleRegistry) and isinstance(updated, ContractRuleRegistry):
            static_old_rules = tuple(rule for rule in previous.rules if rule.instrument.reference_id == contract)
            if not static_old_rules:
                raise ValueError("initial exact-contract rule unavailable")
            old = {contract_rule_content_sha256(rule) for rule in static_old_rules}
            new = {contract_rule_content_sha256(rule) for rule in updated.rules}
        else:
            raise ValueError("contract rule regime changed without a service restart")
        if not old.issubset(new) or (
            updated.release_version == previous.release_version
            and (
                old != new
                or (not initial_projection and updated.expected_content_sha256 != previous.expected_content_sha256)
            )
        ):
            raise ValueError("contract rule release rewrote reviewed history")

    def _require_current_grant(self, symbol: str) -> None:
        current = RecordedAt.from_datetime(self.clock())
        uses = {TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION}
        exchange, variety, _ = _identity(symbol)
        scope = f"{exchange.value}.{variety}"
        effective = [
            grant
            for grant in self.grants
            if scope in grant.varieties
            and uses.issubset(grant.allowed_uses)
            and grant.recorded_at.value <= current.value < grant.effective_until.value
        ]
        if len(effective) != 1:
            self.close()
            raise ValueError(f"{scope}: effective simulation/retention grant required before capture")

    def _snapshot_for_window(self, window: CapturedTqQuoteWindow) -> MarketSnapshot:
        as_of = window.certified.manifest.as_of
        reference = self.registry.resolve(window.actual_contract, as_of)
        if isinstance(reference, Failure):
            raise ValueError(f"actual contract reference unavailable: {reference.message}")
        if not isinstance(reference.target, Instrument):
            raise ValueError("actual contract reference did not resolve to an Instrument")
        market_time = ShanghaiTimestamp.from_iso(
            window.certified.latest_observation.event_time.value.astimezone(ZoneInfo("Asia/Shanghai")).isoformat()
        )
        calendar = self._capture_calendar or self.calendar_provider(as_of)
        instrument = reference.target
        trading_date = TradingDateService(calendar).resolve(instrument.variety, market_time, as_of)
        if isinstance(trading_date, Failure):
            raise ValueError(f"dated calendar unavailable: {trading_date.message}")
        registry = (
            window.dynamic_price_limit_context.derived_registry()
            if window.dynamic_price_limit_context is not None
            else self.rule_registry
        )
        if not isinstance(registry, ContractRuleRegistry):
            raise ValueError("dynamic snapshot lacks same-batch daily limits")
        rule = ContractRuleResolver(registry).resolve(instrument, trading_date.trading_date, as_of)
        if isinstance(rule, Failure):
            raise ValueError(f"exact contract rule unavailable: {rule.message}")
        snapshot = assemble_tq_market_snapshot(
            window.certified,
            trading_date_resolution=trading_date,
            trading_calendar=calendar,
            reference_resolution=reference,
            contract_rule_registry=registry,
            rule_resolution=rule,
            quality_policy=self.quality_policy,
            dynamic_price_limit_context=window.dynamic_price_limit_context,
        )
        _require_approved(snapshot)
        return snapshot

    def _rule_for_fact(self, fact: TqQuoteFact):
        as_of = RecordedAt.from_datetime(fact.acquired_at)
        reference = self.registry.resolve(fact.actual_contract, as_of)
        if isinstance(reference, Failure) or not isinstance(reference.target, Instrument):
            raise ValueError("actual contract reference unavailable for dated rule")
        calendar = self._capture_calendar
        if calendar is None:
            raise ValueError("dated trading calendar unavailable for rule capture")
        market_time = ShanghaiTimestamp.from_iso(fact.source_time.astimezone(ZoneInfo("Asia/Shanghai")).isoformat())
        date = TradingDateService(calendar).resolve(reference.target.variety, market_time, as_of)
        if isinstance(date, Failure):
            raise ValueError(f"dated calendar unavailable for rule capture: {date.message}")
        if isinstance(self.rule_registry, DynamicRuleRelease):
            release = self.rule_registry
            economic = release.rule_for(reference.target, date.trading_date, as_of)
            policy = release.policy_for(date.trading_date, as_of)
            if fact.lower_limit is None or fact.upper_limit is None or fact.price_tick is None:
                raise ValueError("same-batch exact quote is missing daily limits")
            if fact.price_tick != economic.tick_size.amount:
                raise ValueError("same-batch quote tick differs from reviewed economics")
            if any(
                price < fact.lower_limit or price > fact.upper_limit
                for price in (fact.last_price, fact.bid_price, fact.ask_price)
            ):
                raise ValueError("same-batch quote price is outside daily limits")
            key = reference.target.reference_id, date.trading_date
            accepted = self._cycle_daily_facts.get(key)
            if accepted is None and self.daily_limit_lookup is not None:
                accepted = self.daily_limit_lookup(*key)
            candidate = DailyPriceLimitFact.freeze(
                instrument=key[0],
                trading_date=key[1],
                lower=fact.lower_limit,
                upper=fact.upper_limit,
                source_time=RecordedAt.from_datetime(fact.source_time),
                acquired_at=as_of,
                source_quote_sha256=canonical_sha256(fact.to_dict()),
                source_ref=fact.source_ref,
                policy_sha256=policy.content_sha256,
                economic_sha256=economic.content_sha256,
            )
            if accepted is not None:
                if (
                    accepted.lower != candidate.lower
                    or accepted.upper != candidate.upper
                    or accepted.policy_sha256 != candidate.policy_sha256
                    or accepted.economic_sha256 != candidate.economic_sha256
                ):
                    if self.daily_limit_conflict_handler is not None:
                        self.daily_limit_conflict_handler(accepted, candidate)
                    raise ValueError("same-day exact-contract daily limits conflict with durable first quote")
            else:
                accepted = candidate
            self._cycle_daily_facts[key] = accepted
            context = DynamicPriceLimitContext(
                policy,
                economic,
                accepted,
                future_economic_rules=tuple(
                    rule for rule in release.rules if rule.instrument == economic.instrument and rule is not economic
                ),
                future_policies=tuple(
                    item for item in (release.policy, *release.future_policies) if item is not policy
                ),
                simulation_open_grant=(
                    release.open_grant_for(reference.target, as_of)
                    if not economic.offset_rules.open_allowed
                    and date.trading_date.value < economic.delivery_restrictions.new_open_forbidden_from.value
                    and date.trading_date.value < economic.delivery_restrictions.close_only_from.value
                    and date.trading_date.value <= economic.last_trading_date.value
                    else None
                ),
            )
            return DatedRuleSelection(context.derived_rule(), context)
        if not isinstance(self.rule_registry, ContractRuleRegistry):
            raise ValueError("static rule registry unavailable")
        outcome = ContractRuleResolver(self.rule_registry).resolve(reference.target, date.trading_date, as_of)
        if isinstance(outcome, Failure):
            raise ValueError(f"dated contract rule unavailable for quote: {outcome.message}")
        return outcome.rule

    def _retained_api(self, account: str, password: str) -> _QuoteApi:
        if self._api is None:
            self._api = self.api_factory(account, password)
        return _RetainedApi(self._api)

    def close(self) -> None:
        api, self._api = self._api, None
        if api is not None:
            try:
                api.close()
            except Exception:
                # A broken provider session must not block lock release or
                # the next bounded reconnect attempt.
                pass


__all__ = [
    "SimulationRecovery",
    "SimulationRuntime",
    "SimulationServiceAlreadyRunning",
    "TqCaptureSource",
    "consume_approved_snapshot",
]
