from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import futures_agent_os.reference_market_data.tq_retention as retention_module

from futures_agent_os.reference_market_data import (
    DataQualityLevel,
    DatasetLayer,
    DatasetManifest,
    LicenseTerms,
    LocalFileDataStore,
    QualityReport,
    RevisionInfo,
    SourceProvenance,
    StoredDataset,
    TimeCoverage,
    sha256_digest,
)
from futures_agent_os.reference_market_data.tq_retention import (
    _maintenance_lock,
    retain_tq_quote_data,
    utc_retention_cutoff,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt, SchemaVersion


NOW = datetime(2026, 10, 22, 12, 30, tzinfo=UTC)
OLD = NOW - timedelta(days=8)
RECENT = NOW - timedelta(hours=2)


def _manifest(
    layer: DatasetLayer,
    content: bytes,
    at: datetime,
    *,
    upstream: tuple[EntityId, ...] = (),
) -> DatasetManifest:
    recorded = RecordedAt(at)
    return DatasetManifest(
        dataset_id=EntityId.new("dataset"),
        layer=layer,
        object_uri=f"local://tqsdk/{layer.value}/{sha256_digest(content)}",
        content_hash=sha256_digest(content),
        schema_name="tqsdk_quote_q4_window" if upstream and layer == DatasetLayer.NORMALIZED_PIT else "tqsdk_quote_raw",
        schema_version=SchemaVersion(1, 0),
        coverage=TimeCoverage(recorded, recorded),
        instrument_universe=("SHFE.ag2612",),
        provenance=SourceProvenance("tqsdk", "tqsdk://quote", recorded),
        license=LicenseTerms("test", "simulation", "7d", "local", "local"),
        as_of=recorded,
        ingested_at=recorded,
        quality=QualityReport(DataQualityLevel.Q2_RESEARCH, "test", recorded),
        revision=RevisionInfo(1, "test", recorded),
        upstream_manifest_ids=upstream,
    )


def _put(root: Path, manifest: DatasetManifest, content: bytes, *, mtime: datetime = OLD) -> None:
    LocalFileDataStore(root, manifest.layer).put(StoredDataset(manifest, content))
    paths = (
        root / "manifests" / manifest.layer.value / f"{manifest.dataset_id}.json",
        root / "objects" / manifest.content_hash.removeprefix("sha256:"),
    )
    for path in paths:
        os.utime(path, (mtime.timestamp(), mtime.timestamp()))


def test_cutoff_is_exact_elapsed_utc_time() -> None:
    cutoff = utc_retention_cutoff(NOW, 7)
    assert cutoff == datetime(2026, 10, 15, 12, 30, tzinfo=UTC)
    assert utc_retention_cutoff(NOW + timedelta(hours=8), 7) == cutoff + timedelta(hours=8)
    with pytest.raises(ValueError, match="timezone-aware"):
        utc_retention_cutoff(NOW.replace(tzinfo=None), 7)


def test_exact_cutoff_manifest_is_retained_and_earlier_one_expires(tmp_path: Path) -> None:
    cutoff = utc_retention_cutoff(NOW, 7)
    at_cutoff = _manifest(DatasetLayer.RAW, b"at-cutoff", cutoff)
    before = _manifest(DatasetLayer.RAW, b"before-cutoff", cutoff - timedelta(microseconds=1))
    _put(tmp_path, at_cutoff, b"at-cutoff")
    _put(tmp_path, before, b"before-cutoff")
    (tmp_path / "manifests" / "normalized_pit").mkdir()
    boundary_orphan = tmp_path / "objects" / ("e" * 64)
    boundary_orphan.write_bytes(b"boundary")
    cutoff_ns = int(cutoff.timestamp()) * 1_000_000_000 + cutoff.microsecond * 1000
    os.utime(boundary_orphan, ns=(cutoff_ns, cutoff_ns))

    result = retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None)
    assert result.manifests_deleted == 1
    assert result.objects_deleted == 1
    assert boundary_orphan.exists()
    assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(at_cutoff.dataset_id).content == b"at-cutoff"


def test_dry_run_and_apply_preserve_q4_ancestors_and_shared_hashes(tmp_path: Path) -> None:
    raw = _manifest(DatasetLayer.RAW, b"raw-ancestor", OLD)
    normalized = _manifest(DatasetLayer.NORMALIZED_PIT, b"normalized-ancestor", OLD, upstream=(raw.dataset_id,))
    q4 = _manifest(DatasetLayer.NORMALIZED_PIT, b"recent-q4", RECENT, upstream=(normalized.dataset_id,))
    expired = _manifest(DatasetLayer.RAW, b"expired-payload", OLD)
    shared_old = _manifest(DatasetLayer.RAW, b"shared-payload", OLD)
    shared_recent = replace(_manifest(DatasetLayer.RAW, b"shared-payload", RECENT), object_uri=shared_old.object_uri)
    for manifest, content in (
        (raw, b"raw-ancestor"),
        (normalized, b"normalized-ancestor"),
        (q4, b"recent-q4"),
        (expired, b"expired-payload"),
        (shared_old, b"shared-payload"),
        (shared_recent, b"shared-payload"),
    ):
        _put(tmp_path, manifest, content)
    orphan = tmp_path / "objects" / ("f" * 64)
    orphan.write_bytes(b"old orphan")
    os.utime(orphan, (OLD.timestamp(), OLD.timestamp()))
    (tmp_path / "manifests" / "raw" / ".DS_Store").write_bytes(b"finder")

    dry = retain_tq_quote_data(tmp_path, now=NOW, progress=lambda _: None)
    assert not dry.applied
    assert dry.manifests_expired == 2
    assert dry.objects_expired == 2
    assert dry.manifests_deleted == dry.objects_deleted == 0
    assert dry.candidate_allocated_bytes > 0
    assert dry.pinned_ancestor_manifests == 2
    assert orphan.exists()

    applied = retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None)
    assert applied.manifests_deleted == 2
    assert applied.objects_deleted == 2
    assert applied.allocated_bytes_deleted > 0
    assert not orphan.exists()
    assert not (tmp_path / "objects" / expired.content_hash.removeprefix("sha256:")).exists()
    for manifest in (raw, normalized, q4, shared_recent):
        assert LocalFileDataStore(tmp_path, manifest.layer).get(manifest.dataset_id).manifest == manifest
    repeated = retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None)
    assert repeated.manifests_deleted == repeated.objects_deleted == 0
    assert repeated.allocated_bytes_deleted == 0


def test_malformed_manifest_aborts_before_any_deletion(tmp_path: Path) -> None:
    expired = _manifest(DatasetLayer.RAW, b"expired", OLD)
    _put(tmp_path, expired, b"expired")
    (tmp_path / "manifests" / "normalized_pit").mkdir()
    bad = tmp_path / "manifests" / "raw" / "broken.json"
    bad.write_text(json.dumps(["not a manifest"]))
    os.utime(bad, (OLD.timestamp(), OLD.timestamp()))
    with pytest.raises(ValueError, match="invalid quote manifest"):
        retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None)
    assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(expired.dataset_id).content == b"expired"


def test_transient_partial_new_manifest_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    current = datetime.now(UTC)
    fresh = _manifest(DatasetLayer.RAW, b"fresh", current)
    _put(tmp_path, fresh, b"fresh", mtime=current)
    (tmp_path / "manifests" / "normalized_pit").mkdir()
    original_parse = retention_module._parse_manifest
    attempts = 0

    def partial_then_complete(path: Path, layer: str) -> retention_module._Manifest:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise json.JSONDecodeError("partial write", "{", 1)
        return original_parse(path, layer)

    monkeypatch.setattr(retention_module, "_parse_manifest", partial_then_complete)
    result = retain_tq_quote_data(tmp_path, now=current, progress=lambda _: None)
    assert attempts == 3
    assert result.manifests_scanned == 1
    assert result.manifests_expired == 0


def test_missing_recent_ancestor_aborts_before_deletion(tmp_path: Path) -> None:
    expired = _manifest(DatasetLayer.RAW, b"expired", OLD)
    recent = _manifest(DatasetLayer.NORMALIZED_PIT, b"recent", RECENT, upstream=(EntityId.new("dataset"),))
    _put(tmp_path, expired, b"expired")
    _put(tmp_path, recent, b"recent")
    with pytest.raises(ValueError, match="missing ancestor"):
        retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None)
    assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(expired.dataset_id).content == b"expired"


def test_fresh_writer_files_created_after_index_are_retained(tmp_path: Path) -> None:
    expired = _manifest(DatasetLayer.RAW, b"expired", OLD)
    _put(tmp_path, expired, b"expired")
    (tmp_path / "manifests" / "normalized_pit").mkdir()
    fresh = _manifest(DatasetLayer.RAW, b"fresh", RECENT)
    created = False
    writer = None

    def progress(event: dict[str, object]) -> None:
        nonlocal created, writer
        if event["phase"] == "manifest_sweep" and not created:
            created = True
            writer = threading.Thread(
                target=lambda: LocalFileDataStore(tmp_path, DatasetLayer.RAW).put(StoredDataset(fresh, b"fresh"))
            )
            writer.start()

    result = retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=progress)
    assert created and writer is not None
    writer.join(timeout=10)
    assert not writer.is_alive()
    assert result.manifests_deleted == 1
    assert result.objects_deleted == 1
    assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(fresh.dataset_id).content == b"fresh"


def test_overlapping_runs_and_cli_nonlive_apply_rejected(tmp_path: Path) -> None:
    with _maintenance_lock(tmp_path):
        with pytest.raises(ValueError, match="another quote retention"):
            with _maintenance_lock(tmp_path):
                pass
    script = Path(__file__).resolve().parents[2] / "scripts" / "prune_grok_quote_data.py"
    completed = subprocess.run(
        [sys.executable, str(script), "--root", str(tmp_path), "--apply"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 2
    assert "exact grok-tq-data root" in completed.stderr
