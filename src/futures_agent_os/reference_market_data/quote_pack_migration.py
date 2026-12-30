"""Bounded, verified legacy quote migration; copying is the default."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from futures_agent_os.shared_kernel import EntityId

from .data_lake import DatasetLayer, LocalFileDataStore
from .quote_packs import _connection, _seal, get_packed, put_packed, quote_storage_lock
from .tq_retention import _parse_manifest, _validate_layout


@dataclass(slots=True)
class QuoteMigrationReport:
    scanned: int = 0
    selected: int = 0
    verified: int = 0
    manifests_removed: int = 0
    objects_removed: int = 0
    source_allocated_bytes_removed: int = 0


def migrate_quote_files(
    root: Path,
    *,
    apply: bool = False,
    remove_source: bool = False,
    limit: int = 10000,
    progress: Callable[[QuoteMigrationReport], None] | None = None,
) -> QuoteMigrationReport:
    """Copy at most ``limit`` records and verify committed readback before removal.

    An on-disk reference index protects shared legacy objects. The exclusive
    root lock excludes retention and all cooperating writers/readers. Original
    modification times carry through to packed retention. A crash can leave
    duplicate files or orphan source objects; committed datasets remain readable
    and retries verify the existing packed record before removing any source.
    """
    if limit < 1 or (remove_source and not apply):
        raise ValueError("positive limit required; source removal requires apply")
    root = root.resolve()
    _validate_layout(root)
    report = QuoteMigrationReport()
    with quote_storage_lock(root, exclusive=True), tempfile.TemporaryDirectory(prefix="fao-pack-migration-") as scratch:
        with sqlite3.connect(Path(scratch) / "references.sqlite") as index:
            index.execute("CREATE TABLE refs (digest TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID")
            # Parse the entire legacy namespace before any mutation, including
            # records outside the selected limit which may share object bytes.
            for layer in ("raw", "normalized_pit"):
                with os.scandir(root / "manifests" / layer) as entries:
                    for entry in entries:
                        if entry.name == ".DS_Store":
                            continue
                        if not entry.is_file(follow_symlinks=False) or not entry.name.endswith(".json"):
                            raise ValueError(f"unexpected quote manifest entry: {entry.path}")
                        manifest = _parse_manifest(Path(entry.path), layer)
                        report.scanned += 1
                        if progress is not None and report.scanned % 1000 == 0:
                            progress(report)
                        index.execute(
                            "INSERT INTO refs VALUES (?,1) ON CONFLICT(digest) DO UPDATE SET n=n+1",
                            (manifest.digest.hex(),),
                        )
            for layer in (DatasetLayer.RAW, DatasetLayer.NORMALIZED_PIT):
                store = LocalFileDataStore(root, layer)
                with os.scandir(root / "manifests" / layer.value) as entries:
                    for entry in entries:
                        if entry.name == ".DS_Store" or report.selected >= limit:
                            continue
                        path = Path(entry.path)
                        parsed = _parse_manifest(path, layer.value)
                        dataset = store._get_unlocked(EntityId.parse(parsed.dataset_id))
                        report.selected += 1
                        if apply:
                            physical_ns = path.stat().st_mtime_ns
                            put_packed(root, dataset, locked=True, physical_ns=physical_ns)
                            if get_packed(root, layer.value, parsed.dataset_id) != dataset:
                                raise ValueError("packed migration readback differs from source")
                            report.verified += 1
                            if remove_source:
                                size = path.stat().st_blocks * 512
                                path.unlink()
                                report.manifests_removed += 1
                                report.source_allocated_bytes_removed += size
                                digest = parsed.digest.hex()
                                index.execute("UPDATE refs SET n=n-1 WHERE digest=?", (digest,))
                                if index.execute("SELECT n FROM refs WHERE digest=?", (digest,)).fetchone()[0] == 0:
                                    object_path = root / "objects" / digest
                                    size = object_path.stat().st_blocks * 512
                                    object_path.unlink()
                                    report.objects_removed += 1
                                    report.source_allocated_bytes_removed += size
                        if progress is not None and report.selected % 1000 == 0:
                            progress(report)
            if apply:
                with _connection(root, create=True) as connection, connection:
                    connection.execute("BEGIN IMMEDIATE")
                    _seal(connection, force=True)
    return report
