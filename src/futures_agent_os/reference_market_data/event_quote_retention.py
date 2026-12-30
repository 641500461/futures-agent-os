"""RAM-only ordinary quotes and immutable event evidence for configured exact futures contracts.

This journal stores observations and references, never orders, fills, account
balances or execution authority. Business owners remain the source of truth.
An event captures only its observed pre-event window, never invented history.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Any, Iterator


from .instrument_registry import Instrument


_LINK_KINDS = frozenset({"decision", "order", "fill", "authority", "risk", "account", "rule", "source_grant", "event"})


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("event quotes require timezone-aware timestamps")
    return value.astimezone(UTC)


def _text(value: str, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 4096:
        raise ValueError(f"{label} requires bounded nonempty text")
    return value


def _contract(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("event quotes require an exact futures contract")
    try:
        return Instrument.from_reference_id(value.upper()).reference_id
    except ValueError:
        raise ValueError("event quotes require an exact futures contract") from None


def _json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()


@dataclass(frozen=True, slots=True)
class QuoteSample:
    actual_contract: str
    source_at: datetime
    available_at: datetime
    values: Mapping[str, object]
    source_ref: str

    def to_dict(self) -> dict[str, object]:
        source_at, available_at = _utc(self.source_at), _utc(self.available_at)
        if source_at > available_at:
            raise ValueError("quote source time cannot follow available time")
        if (
            not isinstance(self.values, Mapping)
            or not self.values
            or any(not isinstance(key, str) for key in self.values)
        ):
            raise ValueError("quote values require a nonempty string-keyed mapping")
        return {
            "actual_contract": _contract(self.actual_contract),
            "source_at": source_at.isoformat(),
            "available_at": available_at.isoformat(),
            "values": dict(self.values),
            "source_ref": _text(self.source_ref, "source_ref"),
        }


@dataclass(frozen=True, slots=True)
class EventLink:
    kind: str
    reference: str

    def to_dict(self) -> dict[str, str]:
        if self.kind not in _LINK_KINDS:
            raise ValueError("event link must name a supported authoritative owner reference")
        return {"kind": self.kind, "reference": _text(self.reference, "event reference")}


@dataclass(frozen=True, slots=True)
class _Buffered:
    source_at: datetime
    available_at: datetime
    identity: bytes
    payload: bytes


@dataclass(slots=True)
class _ContractBuffer:
    records: deque[_Buffered] = field(default_factory=deque)
    identities: dict[datetime, bytes] = field(default_factory=dict)
    byte_count: int = 0
    evicted_through: datetime | None = None
    eviction_reason: str | None = None
    last_source_at: datetime | None = None
    last_identity: bytes | None = None
    last_available_at: datetime | None = None


class RollingQuoteBuffer:
    """Hard bounds by contract count, records, bytes and wall-clock horizon."""

    def __init__(
        self,
        *,
        started_at: datetime,
        max_samples: int = 2048,
        max_bytes_per_contract: int = 4 * 1024 * 1024,
        max_contracts: int = 4,
        retention: timedelta = timedelta(minutes=15),
        max_gap: timedelta = timedelta(seconds=5),
    ) -> None:
        if any(
            isinstance(value, bool) or not isinstance(value, int) or value < 1
            for value in (max_samples, max_bytes_per_contract, max_contracts)
        ):
            raise ValueError("rolling quote limits must be positive integers")
        if retention <= timedelta(0) or max_gap <= timedelta(0):
            raise ValueError("rolling quote time limits must be positive")
        self.started_at = _utc(started_at)
        self.max_samples = max_samples
        self.max_bytes_per_contract = max_bytes_per_contract
        self.max_contracts = max_contracts
        self.retention = retention
        self.max_gap = max_gap
        self._contracts: dict[str, _ContractBuffer] = {}
        self._lock = RLock()

    def observe(self, sample: QuoteSample) -> bool:
        """Return false for exact source duplicates; never access the filesystem."""
        payload = sample.to_dict()
        encoded = _json(payload)
        if len(encoded) > min(65536, self.max_bytes_per_contract):
            raise ValueError("quote exceeds the bounded sample payload limit")
        contract = str(payload["actual_contract"])
        source_at, available_at = _utc(sample.source_at), _utc(sample.available_at)
        if available_at < self.started_at:
            raise ValueError("quote availability precedes this observation process")
        identity = hashlib.sha256(_json({"values": payload["values"], "source_ref": sample.source_ref})).digest()
        with self._lock:
            if contract not in self._contracts:
                if len(self._contracts) >= self.max_contracts:
                    raise ValueError("exact-contract rolling buffer limit reached")
                self._contracts[contract] = _ContractBuffer()
            state = self._contracts[contract]
            if state.last_available_at is not None and available_at < state.last_available_at:
                raise ValueError("out-of-order availability timestamp")
            existing = state.last_identity if source_at == state.last_source_at else state.identities.get(source_at)
            if existing is not None and existing != identity:
                raise ValueError("conflicting source observation at the same timestamp")
            if existing is None and state.last_source_at is not None and source_at < state.last_source_at:
                raise ValueError("out-of-order source or availability timestamp")
            # Evict by advancing observation time even when the source quote
            # is unchanged. Keep only one high-water identity after eviction.
            while state.records and state.records[0].available_at < available_at - self.retention:
                removed = state.records.popleft()
                state.identities.pop(removed.source_at)
                state.byte_count -= len(removed.payload)
                state.evicted_through, state.eviction_reason = removed.source_at, "TIME_LIMIT"
            state.last_available_at = available_at
            if existing is not None:
                return False
            state.records.append(_Buffered(source_at, available_at, identity, encoded))
            state.identities[source_at] = identity
            state.byte_count += len(encoded)
            state.last_source_at, state.last_identity = source_at, identity
            while state.records:
                first = state.records[0]
                reason = (
                    "TIME_LIMIT"
                    if first.available_at < available_at - self.retention
                    else "COUNT_LIMIT"
                    if len(state.records) > self.max_samples
                    else "BYTE_LIMIT"
                    if state.byte_count > self.max_bytes_per_contract
                    else None
                )
                if reason is None:
                    break
                removed = state.records.popleft()
                state.identities.pop(removed.source_at)
                state.byte_count -= len(removed.payload)
                state.evicted_through, state.eviction_reason = removed.source_at, reason
            return True

    def stats(self) -> dict[str, object]:
        with self._lock:
            return {
                "contracts": len(self._contracts),
                "samples": sum(len(item.records) for item in self._contracts.values()),
                "payload_bytes": sum(item.byte_count for item in self._contracts.values()),
                "ordinary_quotes_persisted": False,
            }

    def snapshot(self, actual_contract: str, *, event_at: datetime, window_before: timedelta) -> dict[str, object]:
        contract, end = _contract(actual_contract), _utc(event_at)
        if window_before <= timedelta(0) or window_before > self.retention:
            raise ValueError("event window must be positive and within rolling retention")
        start = end - window_before
        with self._lock:
            state = self._contracts.get(contract)
            observations = (
                tuple(item for item in state.records if start <= item.source_at <= end and item.available_at <= end)
                if state
                else ()
            )
            gaps: list[dict[str, str]] = []

            def gap(left: datetime, right: datetime, reason: str) -> None:
                if left < right:
                    gaps.append({"start": left.isoformat(), "end": right.isoformat(), "reason": reason})

            if start < self.started_at:
                gap(start, min(end, self.started_at), "BEFORE_PROCESS_START_UNOBSERVED")
            if not observations:
                gap(max(start, self.started_at), end, "NO_OBSERVATIONS")
            else:
                first, last = observations[0], observations[-1]
                reason = (
                    state.eviction_reason
                    if state and state.evicted_through and state.evicted_through >= start
                    else "NO_OBSERVATIONS"
                )
                gap(max(start, self.started_at), first.source_at, reason or "NO_OBSERVATIONS")
                for left, right in zip(observations, observations[1:]):
                    if right.source_at - left.source_at > self.max_gap:
                        gap(left.source_at, right.source_at, "NO_OBSERVATION_IN_INTERVAL")
                if end - last.source_at > self.max_gap:
                    gap(last.source_at, end, "NO_OBSERVATION_IN_INTERVAL")
            return {
                "actual_contract": contract,
                "requested_start": start.isoformat(),
                "requested_end": end.isoformat(),
                "process_started_at": self.started_at.isoformat(),
                "quotes": [json.loads(item.payload) for item in observations],
                "gaps": gaps,
                "coverage": "PARTIAL" if gaps else "OBSERVED_WINDOW",
                "completeness": "OBSERVATIONS_ONLY_NOT_EXCHANGE_COMPLETE",
                "post_event_quotes_included": False,
            }


@contextmanager
def _journal_reader(path: Path) -> Iterator[sqlite3.Connection]:
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=60)
    except sqlite3.OperationalError as error:
        if getattr(error, "sqlite_errorcode", None) not in {sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY}:
            raise
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=60)
    try:
        yield connection
    finally:
        connection.close()


class EventQuoteJournal:
    """Lazy durable event evidence. Construction and ordinary quote intake do no IO."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()

    def freeze(
        self,
        *,
        event_id: str,
        event_kind: str,
        event_at: datetime,
        actual_contract: str,
        reasoning_basis: Mapping[str, object],
        links: tuple[EventLink, ...],
        buffer: RollingQuoteBuffer,
        window_before: timedelta = timedelta(minutes=5),
    ) -> dict[str, Any]:
        if not isinstance(reasoning_basis, Mapping) or not reasoning_basis or len(links) > 256:
            raise ValueError("event requires bounded reasoning basis and owner links")
        request = {
            "event_id": _text(event_id, "event_id"),
            "event_kind": _text(event_kind, "event_kind"),
            "event_at": _utc(event_at).isoformat(),
            "actual_contract": _contract(actual_contract),
            "reasoning_basis": dict(reasoning_basis),
            "links": [item.to_dict() for item in links],
            "window_before_microseconds": window_before // timedelta(microseconds=1),
        }
        encoded_request = _json(request)
        if len(encoded_request) > 1024 * 1024:
            raise ValueError("event reasoning and links exceed the payload limit")
        if self.path.exists():
            with _journal_reader(self.path) as reader:
                try:
                    existing = reader.execute("SELECT request,payload FROM events WHERE id=?", (event_id,)).fetchone()
                except sqlite3.OperationalError as error:
                    # Another first-event writer may have created the file but
                    # not yet committed the schema. Its transaction below is
                    # still the authoritative identity arbitration point.
                    if str(error) != "no such table: events":
                        raise
                    existing = None
                if existing is not None:
                    if bytes(existing[0]) != encoded_request:
                        raise ValueError("immutable event_id already has different evidence intent")
                    return json.loads(gzip.decompress(existing[1]))
        # Build before creating any durable state; validation failures leave no
        # empty journal. Existing event retries keep their original RAM window.
        window = buffer.snapshot(actual_contract, event_at=event_at, window_before=window_before)
        event = {
            "schema": "event-quote-evidence.v1",
            "boundary": "RESEARCH_AND_SIMULATION_ONLY",
            "business_authority": False,
            **request,
            "quote_window": window,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=60)
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, event_at TEXT NOT NULL, request BLOB NOT NULL, payload BLOB NOT NULL) WITHOUT ROWID"
            )
            connection.execute("CREATE INDEX IF NOT EXISTS event_time ON events(event_at DESC,id DESC)")
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = connection.execute("SELECT request,payload FROM events WHERE id=?", (event_id,)).fetchone()
                if existing is not None:
                    if bytes(existing[0]) != encoded_request:
                        raise ValueError("immutable event_id already has different evidence intent")
                    return json.loads(gzip.decompress(existing[1]))
                connection.execute(
                    "INSERT INTO events VALUES (?,?,?,?)",
                    (event_id, request["event_at"], encoded_request, gzip.compress(_json(event), mtime=0)),
                )
            return event
        finally:
            connection.close()

    def get(self, event_id: str) -> dict[str, Any]:
        if not self.path.exists():
            raise FileNotFoundError(event_id)
        with _journal_reader(self.path) as connection:
            row = connection.execute("SELECT payload FROM events WHERE id=?", (event_id,)).fetchone()
            if row is None:
                raise FileNotFoundError(event_id)
            return json.loads(gzip.decompress(row[0]))

    def list_events(self, *, limit: int = 100) -> tuple[dict[str, Any], ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("event listing limit must be between1and1000")
        if not self.path.exists():
            return ()
        with _journal_reader(self.path) as connection:
            return tuple(
                json.loads(gzip.decompress(row[0]))
                for row in connection.execute(
                    "SELECT payload FROM events ORDER BY event_at DESC,id DESC LIMIT ?", (limit,)
                )
            )
