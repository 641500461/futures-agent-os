"""On-demand local maintenance read of the pilot's existing in-process Q4 snapshots."""

from __future__ import annotations
from collections.abc import Callable
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import socket
from zoneinfo import ZoneInfo
from threading import Event, Thread
from typing import Any

from futures_agent_os.adapters.main_market_ingress import MainMarketIngress
from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    ContractRuleResolver,
    MarketSnapshot,
    SessionPhase,
    SnapshotPurpose,
)
from futures_agent_os.reference_market_data.market_snapshots import _observation_content_sha256
from futures_agent_os.shared_kernel import Failure, RecordedAt, TradingDate


class CurrentQ4Unavailable(ValueError):
    pass


def require(value: object, reason: str) -> None:
    if not value:
        raise CurrentQ4Unavailable(reason)


def snapshot_record(snapshot: MarketSnapshot, cutoff: datetime) -> dict[str, Any]:
    require(snapshot.eligible_for(SnapshotPurpose.EXECUTION) is None, "NOT_EXECUTION_QUALIFIED")
    resolution = snapshot.trading_date_resolution
    active = [
        (s.name, ph)
        for s in resolution.schedule.sessions
        for ph in s.phases
        if ph.phase is SessionPhase.CONTINUOUS and ph.starts_at.value <= cutoff < ph.ends_at.value
    ]
    require(len(active) == 1, "NO_ACTIVE_CONTINUOUS_PHASE")
    session, phase = active[0]
    newest = max(
        snapshot.active_observations, key=lambda ob: (ob.event_time.value, ob.available_time.value, ob.source_sequence)
    )
    instrument = snapshot.rule_resolution.rule.instrument.reference_id
    require(newest.reference.reference_id == instrument, "OBSERVATION_INSTRUMENT_MISMATCH")
    require(
        all(v is not None for v in (newest.bid_price, newest.ask_price, newest.bid_size, newest.ask_size)),
        "INCOMPLETE_QUOTE",
    )
    assert newest.bid_price and newest.ask_price and newest.bid_size and newest.ask_size
    return {
        "instrument": instrument,
        "trading_date": str(resolution.trading_date),
        "session": session,
        "phase_start": phase.starts_at.value.isoformat(),
        "phase_end": phase.ends_at.value.isoformat(),
        "calendar_source_ref": resolution.schedule.provenance.source_ref,
        "snapshot_id": str(snapshot.snapshot_id),
        "snapshot_sha256": snapshot.expected_content_sha256,
        "observation_sha256": _observation_content_sha256(newest),
        "quality": snapshot.dataset_manifest.quality.level.value,
        "source_ref": newest.source.source_ref,
        "event_time": newest.event_time.value.isoformat(),
        "available_time": newest.available_time.value.isoformat(),
        "ingested_at": newest.ingested_at.value.isoformat(),
        "as_of": snapshot.as_of.value.isoformat(),
        "bid": str(newest.bid_price.amount),
        "ask": str(newest.ask_price.amount),
        "bid_size": str(newest.bid_size.amount),
        "ask_size": str(newest.ask_size.amount),
    }


def paired_read(
    ingress: MainMarketIngress, config: str, rules: ContractRuleRegistry, cutoff: datetime
) -> dict[str, Any]:
    at = RecordedAt.from_datetime(cutoff)
    # A currently observed dated calendar proves each included source's phase.
    # Missing sources may be excluded only by visible exact-contract rules whose
    # explicit local periods cannot contain this clock time.
    local_time = cutoff.astimezone(ZoneInfo("Asia/Shanghai")).time()
    rows = []
    missing = []
    instruments = tuple(sorted(ingress.instruments))
    snapshots = ingress.maybe_current_snapshots(instruments, at)
    for instrument, snapshot in zip(instruments, snapshots, strict=True):
        if snapshot is None:
            missing.append(instrument)
            continue
        try:
            rows.append(snapshot_record(snapshot, cutoff))
        except CurrentQ4Unavailable as error:
            if str(error) != "NO_ACTIVE_CONTINUOUS_PHASE":
                raise
            missing.append(instrument)
    require(rows, "NO_CURRENT_OBSERVATION_SESSION")
    dates = {row["trading_date"] for row in rows}
    require(len(dates) == 1, "CURRENT_TRADING_DATES_DIFFER")
    trading_date = TradingDate.parse(rows[0]["trading_date"])
    excluded = []
    for instrument in missing:
        targets = {rule.instrument for rule in rules.rules if rule.instrument.reference_id == instrument}
        require(len(targets) == 1, "NO_VISIBLE_EXACT_RULE")
        result = ContractRuleResolver(rules).resolve(next(iter(targets)), trading_date, at)
        require(not isinstance(result, Failure), "NO_VISIBLE_EXACT_RULE")
        assert not isinstance(result, Failure)
        periods = [(s.opens_at.isoformat(), s.closes_at.isoformat()) for s in result.rule.sessions]
        require(periods, "NO_EXPLICIT_SESSION_PERIODS")
        for session in result.rule.sessions:
            start, end = session.opens_at, session.closes_at
            active = start <= local_time < end if start < end else local_time >= start or local_time < end
            require(not active, "REQUIRED_CURRENT_SNAPSHOTS_MISSING")
        excluded.append(
            {
                "instrument": instrument,
                "reason": "NOT_APPLICABLE_NO_SCHEDULED_NIGHT_SESSION"
                if local_time.hour >= 21 or local_time.hour < 3
                else "NOT_APPLICABLE_NO_SCHEDULED_SESSION",
                "rule_version": result.rule.version,
                "rule_sha256": result.rule_content_sha256,
                "reference": result.provenance.source_ref,
                "trading_date": str(trading_date),
                "periods": periods,
            }
        )
    return {
        "schema": "pilot-current-q4/1",
        "kind": "MAINTENANCE_READ_ONLY",
        "execution_authority": False,
        "pid": os.getpid(),
        "account_id": ingress.account_id,
        "scope": ingress.decision_scope,
        "config_version": config,
        "cutoff": cutoff.isoformat(),
        "sources": rows,
        "not_applicable": excluded,
    }


def socket_path(directory: Path, pid: int) -> Path:
    return directory / f"current-q4-{pid}.sock"


SchedulerStatus = Callable[[], dict[str, dict[str, bool]]]


class CurrentQ4Server:
    """One byte selects a fixed read of current quotes or scheduler status."""

    def __init__(
        self,
        directory: Path,
        ingress: MainMarketIngress,
        config: str,
        rules: ContractRuleRegistry,
        status: SchedulerStatus,
    ) -> None:
        self.path = socket_path(directory, os.getpid())
        self.ingress = ingress
        self.config = config
        self.rules = rules
        self.status = status
        self.stopped = Event()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.thread = Thread(target=self.serve, name="current-q4-read", daemon=True)

    @classmethod
    def start(
        cls,
        directory: Path,
        ingress: MainMarketIngress,
        config: str,
        rules: ContractRuleRegistry,
        status: SchedulerStatus,
    ) -> CurrentQ4Server:
        server = cls(directory, ingress, config, rules, status)
        try:
            server.listener.bind(str(server.path))
        except OSError:
            server.listener.close()
            raise
        try:
            server.path.chmod(0o600)
            server.listener.listen(1)
            server.thread.start()
        except BaseException:
            server.listener.close()
            server.path.unlink(missing_ok=True)
            raise
        return server

    def serve(self) -> None:
        while not self.stopped.is_set():
            try:
                stream, _ = self.listener.accept()
            except OSError:
                return
            with stream:
                if self.stopped.is_set():
                    return
                try:
                    stream.settimeout(1)
                    op = stream.recv(1)
                    if op == b"S":
                        reply = paired_read(self.ingress, self.config, self.rules, datetime.now(UTC))
                    elif op == b"H":
                        reply = {
                            "kind": "MAINTENANCE_MAIN_STATUS",
                            "pid": os.getpid(),
                            "account_id": self.ingress.account_id,
                            "scope": self.ingress.decision_scope,
                            "config_version": self.config,
                        }
                    else:
                        raise CurrentQ4Unavailable("UNKNOWN_READ")
                    reply["schedulers"] = self.status()
                except CurrentQ4Unavailable as exc:
                    reply = {"unavailable": str(exc)}
                except Exception:
                    reply = {"unavailable": "SOURCE_READ_FAILED"}
                try:
                    stream.settimeout(1)
                    stream.sendall(json.dumps(reply).encode() + b"\n")
                except OSError:
                    pass

    def close(self) -> None:
        self.stopped.set()
        # Wake the blocking accept once on shutdown; there is no idle polling.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wake:
            wake.settimeout(2)
            try:
                wake.connect(str(self.path))
            except OSError:
                pass
        self.listener.close()
        self.thread.join(timeout=3)
        self.path.unlink(missing_ok=True)


def fetch_pair(directory: Path, pid: int, *, health_only: bool = False) -> dict[str, Any]:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(str(socket_path(directory, pid)))
        client.sendall(b"H" if health_only else b"S")
        with client.makefile("rb") as stream:
            raw = stream.readline(16385)
            require(len(raw) <= 16384 and raw.endswith(b"\n"), "INVALID_OR_TRUNCATED_RESPONSE")
    reply = json.loads(raw)
    require(isinstance(reply, dict) and "unavailable" not in reply, "SOURCE_PAIR_UNAVAILABLE")
    return reply
