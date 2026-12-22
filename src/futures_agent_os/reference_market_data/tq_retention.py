"""Bounded-memory retention for the local, immutable Tq quote data store.

This maintenance operation does not participate in simulation or review state.
It follows manifest ancestry before expiring old quote files. PostgreSQL facts
and other data roots are deliberately outside its scope.
"""

from __future__ import annotations

import json
import fcntl
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator
from contextlib import contextmanager

from .quote_packs import get_packed, iter_packed, iter_packed_with_times, prune_packed


_HASH = re.compile(r"[0-9a-f]{64}\Z")
_DATASET_ID = re.compile(r"dataset_[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
_LAYERS = ("raw", "normalized_pit")


@dataclass(slots=True)
class RetentionReport:
    root: str
    cutoff_utc: str
    retention_days: int
    applied: bool
    manifests_scanned: int = 0
    manifests_retained: int = 0
    manifests_expired: int = 0
    manifests_deleted: int = 0
    objects_scanned: int = 0
    objects_retained: int = 0
    objects_expired: int = 0
    objects_deleted: int = 0
    logical_bytes_deleted: int = 0
    allocated_bytes_deleted: int = 0
    candidate_logical_bytes: int = 0
    candidate_allocated_bytes: int = 0
    vanished_files: int = 0
    unexpected_files: int = 0
    pinned_ancestor_manifests: int = 0
    packed_records_scanned: int = 0
    packed_records_expired: int = 0
    packed_records_deleted: int = 0
    phase: str = "starting"

    def to_dict(self) -> dict[str, object]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


@dataclass(frozen=True, slots=True)
class _Manifest:
    dataset_id: str
    digest: bytes
    ingested_at: datetime
    upstream_ids: tuple[str, ...]


def utc_retention_cutoff(now: datetime, retention_days: int) -> datetime:
    """Return the exact UTC instant N elapsed 24-hour days before now."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if not 1 <= retention_days <= 366:
        raise ValueError("retention_days must be between 1 and 366")
    return now.astimezone(UTC) - timedelta(days=retention_days)


def _manifest_from_file(path: Path, layer: str) -> _Manifest:
    for delay in (0.05, 0.1, 0.2, None):
        try:
            return _parse_manifest(path, layer)
        except FileNotFoundError:
            raise
        except (KeyError, IndexError, TypeError, UnicodeError, json.JSONDecodeError, ValueError) as error:
            try:
                modified = path.stat().st_mtime
            except FileNotFoundError:
                raise
            if delay is None or not 0 <= time.time() - modified <= 2:
                raise ValueError(f"invalid quote manifest {path}: {error}") from error
            time.sleep(delay)
    raise AssertionError("unreachable manifest retry state")


def _parse_manifest(path: Path, layer: str) -> _Manifest:
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError("manifest must be a JSON object")
    dataset_id = value["dataset_id"]
    content_hash = value["content_hash"]
    ingested_text = value["ingested_at"]
    upstream = value["upstream_manifest_ids"]
    if (
        value.get("layer") != layer
        or not isinstance(dataset_id, str)
        or not _DATASET_ID.fullmatch(dataset_id)
        or path.name != f"{dataset_id}.json"
        or not isinstance(content_hash, str)
        or not content_hash.startswith("sha256:")
        or not _HASH.fullmatch(content_hash[7:])
        or not isinstance(ingested_text, str)
        or not isinstance(upstream, list)
        or any(not isinstance(item, str) or not _DATASET_ID.fullmatch(item) for item in upstream)
    ):
        raise ValueError("manifest identity, layer, hash, or ancestry is invalid")
    ingested = datetime.fromisoformat(ingested_text.replace("Z", "+00:00"))
    if ingested.tzinfo is None or ingested.utcoffset() != timedelta(0):
        raise ValueError("manifest ingested_at must be UTC")
    return _Manifest(dataset_id, bytes.fromhex(content_hash[7:]), ingested.astimezone(UTC), tuple(upstream))


def _entries(directory: Path) -> Iterator[os.DirEntry[str]]:
    with os.scandir(directory) as entries:
        yield from entries


def _manifest_entries(root: Path, report: RetentionReport) -> Iterator[tuple[str, os.DirEntry[str]]]:
    for layer in _LAYERS:
        directory = root / "manifests" / layer
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError(f"missing or unsafe manifest directory: {directory}")
        for entry in _entries(directory):
            if entry.name == ".DS_Store":
                continue
            try:
                regular = entry.is_file(follow_symlinks=False)
            except FileNotFoundError:
                report.vanished_files += 1
                continue
            if not regular or not entry.name.endswith(".json"):
                raise ValueError(f"unexpected manifest entry: {entry.path}")
            yield layer, entry


def _validate_layout(root: Path) -> None:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("quote data root must be a real directory")
    for name in ("objects", "manifests"):
        directory = root / name
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError(f"missing or unsafe quote data directory: {directory}")
    found = {entry.name for entry in _entries(root / "manifests") if entry.is_dir(follow_symlinks=False)}
    if found != set(_LAYERS):
        raise ValueError(f"unexpected quote manifest layers: {sorted(found)}")


@contextmanager
def _maintenance_lock(root: Path) -> Iterator[None]:
    descriptor = os.open(root / ".tq-retention.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("another quote retention run is active") from error
        yield
    finally:
        os.close(descriptor)


@dataclass(slots=True)
class _Progress:
    report: RetentionReport
    every: int
    emit: Callable[[dict[str, object]], None]
    _stop: threading.Event = field(default_factory=threading.Event)
    _thread: threading.Thread | None = None

    def start(self) -> None:
        self.update("manifest_index")
        self._thread = threading.Thread(target=self._heartbeat, name="tq-retention-progress", daemon=True)
        self._thread.start()

    def _heartbeat(self) -> None:
        while not self._stop.wait(15):
            self.emit(self.report.to_dict())

    def update(self, phase: str) -> None:
        self.report.phase = phase
        self.emit(self.report.to_dict())

    def tick(self, scanned: int) -> None:
        if scanned and scanned % self.every == 0:
            self.emit(self.report.to_dict())

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)


def _create_index(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA journal_mode=OFF")
    connection.execute("PRAGMA synchronous=OFF")
    connection.execute("PRAGMA cache_size=-16384")
    connection.execute("CREATE TABLE pinned_hash (digest BLOB PRIMARY KEY) WITHOUT ROWID")
    connection.execute("CREATE TABLE pinned_manifest (id TEXT PRIMARY KEY) WITHOUT ROWID")
    connection.execute("CREATE TABLE ancestors (id TEXT PRIMARY KEY, visited INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID")
    connection.execute("CREATE INDEX ancestor_work ON ancestors (visited, id)")


def _pin(connection: sqlite3.Connection, manifest: _Manifest) -> None:
    connection.execute("INSERT OR IGNORE INTO pinned_hash VALUES (?)", (manifest.digest,))
    connection.execute("INSERT OR IGNORE INTO pinned_manifest VALUES (?)", (manifest.dataset_id,))
    connection.executemany(
        "INSERT OR IGNORE INTO ancestors(id) VALUES (?)", ((item,) for item in manifest.upstream_ids)
    )


def _resolve_ancestors(
    root: Path, connection: sqlite3.Connection, report: RetentionReport, progress: _Progress
) -> None:
    progress.update("ancestor_closure")
    while True:
        rows = connection.execute("SELECT id FROM ancestors WHERE visited=0 LIMIT 1000").fetchall()
        if not rows:
            return
        for (dataset_id,) in rows:
            connection.execute("UPDATE ancestors SET visited=1 WHERE id=?", (dataset_id,))
            if connection.execute("SELECT 1 FROM pinned_manifest WHERE id=?", (dataset_id,)).fetchone():
                continue
            for layer in _LAYERS:
                path = root / "manifests" / layer / f"{dataset_id}.json"
                try:
                    manifest = _manifest_from_file(path, layer)
                except FileNotFoundError:
                    try:
                        stored = get_packed(root, layer, dataset_id)
                    except FileNotFoundError:
                        continue
                    manifest = _packed_manifest(stored.manifest)
                _pin(connection, manifest)
                report.pinned_ancestor_manifests += 1
                break
            else:
                raise ValueError(f"retained manifest has missing ancestor: {dataset_id}")
            progress.tick(report.pinned_ancestor_manifests)


def _is_pinned(connection: sqlite3.Connection, table: str, key: bytes | str) -> bool:
    return (
        connection.execute(
            f"SELECT 1 FROM {table} WHERE {('digest' if table == 'pinned_hash' else 'id')}=?", (key,)
        ).fetchone()
        is not None
    )


def _packed_manifest(manifest) -> _Manifest:
    return _Manifest(
        str(manifest.dataset_id),
        bytes.fromhex(manifest.content_hash[7:]),
        manifest.ingested_at.value,
        tuple(str(item) for item in manifest.upstream_manifest_ids),
    )


def _stat_regular(entry: os.DirEntry[str], report: RetentionReport) -> os.stat_result | None:
    try:
        if not entry.is_file(follow_symlinks=False):
            report.unexpected_files += 1
            return None
        return entry.stat(follow_symlinks=False)
    except FileNotFoundError:
        report.vanished_files += 1
        return None


def _count_or_delete(path: str, stat: os.stat_result, report: RetentionReport, *, manifest: bool) -> None:
    report.candidate_logical_bytes += stat.st_size
    report.candidate_allocated_bytes += stat.st_blocks * 512
    if manifest:
        report.manifests_expired += 1
    else:
        report.objects_expired += 1
    if not report.applied:
        return
    try:
        os.unlink(path)
    except FileNotFoundError:
        report.vanished_files += 1
        return
    if manifest:
        report.manifests_deleted += 1
    else:
        report.objects_deleted += 1
    report.logical_bytes_deleted += stat.st_size
    report.allocated_bytes_deleted += stat.st_blocks * 512


def retain_tq_quote_data(
    root: Path,
    *,
    now: datetime,
    retention_days: int = 7,
    apply: bool = False,
    progress_every: int = 10000,
    progress: Callable[[dict[str, object]], None] | None = None,
) -> RetentionReport:
    """Scan, close references, then expire old manifests and unreferenced objects.

    The library accepts isolated test roots. The CLI restricts real apply to
    the fixed grok-tq-data path. No PostgreSQL or service state is changed.
    """
    if progress_every < 1:
        raise ValueError("progress_every must be positive")
    _validate_layout(root)
    cutoff = utc_retention_cutoff(now, retention_days)
    report = RetentionReport(str(root), cutoff.isoformat().replace("+00:00", "Z"), retention_days, apply)
    sink = progress or (lambda value: print(json.dumps(value, sort_keys=True), file=sys.stderr, flush=True))
    display = _Progress(report, progress_every, sink)
    since_epoch = cutoff - datetime(1970, 1, 1, tzinfo=UTC)
    cutoff_ns = ((since_epoch.days * 86400 + since_epoch.seconds) * 1_000_000 + since_epoch.microseconds) * 1000
    with _maintenance_lock(root), tempfile.TemporaryDirectory(prefix="fao-tq-retention-") as scratch:
        with sqlite3.connect(Path(scratch) / "index.sqlite") as connection:
            _create_index(connection)
            display.start()
            try:
                # All manifests are parsed before the first mutation. Unknown
                # or corrupt metadata therefore fails closed on apply.
                for layer, entry in _manifest_entries(root, report):
                    stat = _stat_regular(entry, report)
                    if stat is None:
                        continue
                    try:
                        manifest = _manifest_from_file(Path(entry.path), layer)
                    except FileNotFoundError:
                        report.vanished_files += 1
                        continue
                    report.manifests_scanned += 1
                    if manifest.ingested_at >= cutoff or stat.st_mtime_ns >= cutoff_ns:
                        _pin(connection, manifest)
                    display.tick(report.manifests_scanned)
                # Packed records participate in the SAME ancestry closure,
                # including references between old files and new batches.
                for stored, physical_ns in iter_packed_with_times(root):
                    manifest = _packed_manifest(stored.manifest)
                    report.packed_records_scanned += 1
                    if manifest.ingested_at >= cutoff or physical_ns >= cutoff_ns:
                        _pin(connection, manifest)
                _resolve_ancestors(root, connection, report, display)
                for stored in iter_packed(root):
                    if not _is_pinned(connection, "pinned_manifest", str(stored.manifest.dataset_id)):
                        report.packed_records_expired += 1
                if apply:
                    report.packed_records_deleted = prune_packed(
                        root, lambda layer, dataset_id: _is_pinned(connection, "pinned_manifest", dataset_id)
                    )
                display.update("manifest_sweep")
                for layer, entry in _manifest_entries(root, report):
                    stat = _stat_regular(entry, report)
                    if stat is None:
                        continue
                    if stat.st_mtime_ns >= cutoff_ns or _is_pinned(connection, "pinned_manifest", entry.name[:-5]):
                        report.manifests_retained += 1
                        continue
                    try:
                        manifest = _manifest_from_file(Path(entry.path), layer)
                    except FileNotFoundError:
                        report.vanished_files += 1
                        continue
                    if manifest.ingested_at >= cutoff:
                        report.manifests_retained += 1
                    else:
                        _count_or_delete(entry.path, stat, report, manifest=True)
                    display.tick(report.manifests_retained + report.manifests_expired)
                display.update("object_sweep")
                for entry in _entries(root / "objects"):
                    report.objects_scanned += 1
                    stat = _stat_regular(entry, report)
                    if stat is None:
                        continue
                    if not _HASH.fullmatch(entry.name):
                        report.unexpected_files += 1
                        continue
                    if stat.st_mtime_ns >= cutoff_ns or _is_pinned(
                        connection, "pinned_hash", bytes.fromhex(entry.name)
                    ):
                        report.objects_retained += 1
                    else:
                        _count_or_delete(entry.path, stat, report, manifest=False)
                    display.tick(report.objects_scanned)
                display.update("complete")
                return report
            finally:
                display.close()
