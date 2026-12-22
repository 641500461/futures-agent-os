"""Transactional, bounded gzip batches for local quote manifests and bytes.

SQLite owns only physical storage, never market/account truth. Each committed
record is immediately readable; at most 255 small records await batch sealing.
The original complete manifest and content bytes survive unchanged.
"""

from __future__ import annotations

import base64
import errno
import fcntl
import gzip
import json
import os
import sqlite3
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Callable, Iterator

from .data_lake import DatasetManifest, StoredDataset, _manifest_from_json, _manifest_json, sha256_digest

PACK_DATABASE = "quote-packs.sqlite3"
_BATCH_RECORDS = 256
_BATCH_BYTES = 1_048_576


@contextmanager
def quote_storage_lock(root: Path, *, exclusive: bool = False) -> Iterator[None]:
    lock_path = root / ".tq-retention.lock"
    if exclusive:
        root.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    else:
        try:
            descriptor = os.open(lock_path, os.O_RDONLY)
        except FileNotFoundError:
            try:
                descriptor = os.open(lock_path, os.O_RDONLY | os.O_CREAT, 0o600)
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EPERM, errno.EROFS}:
                    raise
                # Immutable, read-only legacy roots may predate the lock.
                # Recheck its publication before proceeding without one.
                try:
                    descriptor = os.open(lock_path, os.O_RDONLY)
                except FileNotFoundError:
                    yield
                    return
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(descriptor)


@contextmanager
def _connection(root: Path, *, create: bool = False, reader: bool = False) -> Iterator[sqlite3.Connection]:
    path = root / PACK_DATABASE
    uri = path.as_uri() + ("?mode=rwc" if create else "?mode=rw")
    try:
        # Prefer rw when available so SQLite can recover a hot journal after
        # a crashed writer. Immutable copies also support true read-only IO.
        connection = sqlite3.connect(uri, uri=True, timeout=60)
    except sqlite3.OperationalError as error:
        if not reader or getattr(error, "sqlite_errorcode", None) not in {
            sqlite3.SQLITE_CANTOPEN,
            sqlite3.SQLITE_READONLY,
        }:
            raise
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=60)
    try:
        connection.execute("PRAGMA synchronous=FULL")
        if create:
            # DELETE journal bounds transient disk usage and supports normal
            # readers in other processes without checkpoint lifecycle state.
            connection.execute("CREATE TABLE IF NOT EXISTS batches (id INTEGER PRIMARY KEY, payload BLOB NOT NULL)")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS records ("
                "layer TEXT NOT NULL, id TEXT NOT NULL, batch INTEGER, ordinal INTEGER, payload BLOB, "
                "PRIMARY KEY(layer,id), FOREIGN KEY(batch) REFERENCES batches(id), "
                "CHECK ((batch IS NULL AND ordinal IS NULL AND payload IS NOT NULL) OR "
                "(batch IS NOT NULL AND ordinal IS NOT NULL AND payload IS NULL))) WITHOUT ROWID"
            )
            connection.execute("CREATE INDEX IF NOT EXISTS record_batch ON records(batch)")
        connection.execute("PRAGMA foreign_keys=ON")
        yield connection
    finally:
        connection.close()


def _encode(dataset: StoredDataset, physical_ns: int | None = None) -> bytes:
    return json.dumps(
        [
            json.loads(_manifest_json(dataset.manifest)),
            base64.b64encode(dataset.content).decode("ascii"),
            physical_ns if physical_ns is not None else time.time_ns(),
        ],
        separators=(",", ":"),
    ).encode()


def _decode(payload: bytes) -> StoredDataset:
    manifest, encoded, _ = json.loads(payload)
    result = StoredDataset(_manifest_from_json(json.dumps(manifest).encode()), base64.b64decode(encoded, validate=True))
    if sha256_digest(result.content) != result.manifest.content_hash:
        raise ValueError("stored dataset content hash verification failed")
    return result


def _payload(connection: sqlite3.Connection, row: tuple[object, ...]) -> bytes:
    batch, ordinal, active = row
    if batch is None:
        assert isinstance(active, bytes)
        return active
    packed = connection.execute("SELECT payload FROM batches WHERE id=?", (batch,)).fetchone()
    if packed is None:
        raise ValueError("quote pack references a missing batch")
    return gzip.decompress(packed[0]).splitlines()[int(ordinal)]  # type: ignore[call-overload]


def _seal(connection: sqlite3.Connection, *, force: bool = False) -> None:
    rows = connection.execute("SELECT layer,id,payload FROM records WHERE batch IS NULL ORDER BY layer,id").fetchall()
    if not rows or (not force and len(rows) < _BATCH_RECORDS and sum(len(row[2]) for row in rows) < _BATCH_BYTES):
        return
    cursor = connection.execute(
        "INSERT INTO batches(payload) VALUES (?)", (gzip.compress(b"\n".join(row[2] for row in rows), mtime=0),)
    )
    connection.executemany(
        "UPDATE records SET batch=?,ordinal=?,payload=NULL WHERE layer=? AND id=?",
        ((cursor.lastrowid, position, row[0], row[1]) for position, row in enumerate(rows)),
    )


def put_packed(
    root: Path, dataset: StoredDataset, *, locked: bool = False, physical_ns: int | None = None
) -> DatasetManifest:
    for layer in ("raw", "normalized_pit"):
        (root / "manifests" / layer).mkdir(parents=True, exist_ok=True)
    (root / "objects").mkdir(parents=True, exist_ok=True)
    with (
        nullcontext() if locked else quote_storage_lock(root, exclusive=True),
        _connection(root, create=True) as connection,
        connection,
    ):
        connection.execute("BEGIN IMMEDIATE")
        key = (dataset.manifest.layer.value, str(dataset.manifest.dataset_id))
        row = connection.execute("SELECT batch,ordinal,payload FROM records WHERE layer=? AND id=?", key).fetchone()
        if row is not None:
            if _decode(_payload(connection, row)) != dataset:
                raise ValueError("immutable dataset_id already has a different manifest")
        else:
            connection.execute(
                "INSERT INTO records(layer,id,payload) VALUES (?,?,?)", (*key, _encode(dataset, physical_ns))
            )
            _seal(connection)
    return dataset.manifest


def get_packed(root: Path, layer: str, dataset_id: str) -> StoredDataset:
    if not (root / PACK_DATABASE).exists():
        raise FileNotFoundError(dataset_id)
    with _connection(root, reader=True) as connection:
        connection.execute("BEGIN")
        row = connection.execute(
            "SELECT batch,ordinal,payload FROM records WHERE layer=? AND id=?", (layer, dataset_id)
        ).fetchone()
        if row is None:
            raise FileNotFoundError(dataset_id)
        result = _decode(_payload(connection, row))
        if result.manifest.layer.value != layer or str(result.manifest.dataset_id) != dataset_id:
            raise ValueError("stored dataset manifest does not match identity or store layer")
        return result


def iter_packed(root: Path) -> Iterator[StoredDataset]:
    for dataset, _ in iter_packed_with_times(root):
        yield dataset


def iter_packed_with_times(root: Path) -> Iterator[tuple[StoredDataset, int]]:
    """Stream checked live records, bounded by one batch; maintenance lock held."""
    if not (root / PACK_DATABASE).exists():
        return

    def checked(payload: bytes, layer: str, dataset_id: str) -> tuple[StoredDataset, int]:
        result = _decode(payload)
        physical_ns = json.loads(payload)[2]
        if result.manifest.layer.value != layer or str(result.manifest.dataset_id) != dataset_id:
            raise ValueError("packed manifest does not match record identity or layer")
        if not isinstance(physical_ns, int):
            raise ValueError("invalid packed publication time")
        return result, physical_ns

    with _connection(root, reader=True) as connection:
        connection.execute("BEGIN")
        for layer, dataset_id, payload in connection.execute(
            "SELECT layer,id,payload FROM records WHERE batch IS NULL"
        ):
            yield checked(payload, layer, dataset_id)
        for batch, compressed in connection.execute("SELECT id,payload FROM batches"):
            live = {
                row[2]: (row[0], row[1])
                for row in connection.execute("SELECT layer,id,ordinal FROM records WHERE batch=?", (batch,))
            }
            payloads = gzip.decompress(compressed).splitlines()
            for ordinal, (layer, dataset_id) in live.items():
                yield checked(payloads[ordinal], layer, dataset_id)


def prune_packed(root: Path, retained: Callable[[str, str], bool]) -> int:
    """Delete expired records and reclaim space, under the maintenance lock.

    Each batch rewrite commits atomically. An interruption leaves either the
    old or new readable batch. VACUUM may be retried independently.
    """
    if not (root / PACK_DATABASE).exists():
        return 0
    deleted = 0
    with _connection(root) as connection:
        with connection:
            for layer, dataset_id in connection.execute("SELECT layer,id FROM records WHERE batch IS NULL").fetchall():
                if not retained(layer, dataset_id):
                    connection.execute("DELETE FROM records WHERE layer=? AND id=?", (layer, dataset_id))
                    deleted += 1
        batches = [row[0] for row in connection.execute("SELECT id FROM batches")]
        for batch in batches:
            with connection:
                rows = connection.execute("SELECT layer,id,ordinal FROM records WHERE batch=?", (batch,)).fetchall()
                expired = [(row[0], row[1]) for row in rows if not retained(row[0], row[1])]
                if not expired:
                    continue
                payloads = gzip.decompress(
                    connection.execute("SELECT payload FROM batches WHERE id=?", (batch,)).fetchone()[0]
                ).splitlines()
                connection.executemany("DELETE FROM records WHERE layer=? AND id=?", expired)
                survivors = [row for row in rows if retained(row[0], row[1])]
                if survivors:
                    compressed = gzip.compress(b"\n".join(payloads[row[2]] for row in survivors), mtime=0)
                    connection.execute("UPDATE batches SET payload=? WHERE id=?", (compressed, batch))
                    connection.executemany(
                        "UPDATE records SET ordinal=? WHERE layer=? AND id=?",
                        ((i, row[0], row[1]) for i, row in enumerate(survivors)),
                    )
                else:
                    connection.execute("DELETE FROM batches WHERE id=?", (batch,))
                deleted += len(expired)
        connection.execute("VACUUM")
    return deleted


def seal_packed(root: Path) -> None:
    """Seal a partial batch, useful after bounded historical migration."""
    with quote_storage_lock(root), _connection(root, create=True) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        _seal(connection, force=True)
