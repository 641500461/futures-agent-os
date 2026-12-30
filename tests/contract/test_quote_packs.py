from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3

import pytest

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
from futures_agent_os.reference_market_data import quote_packs
from futures_agent_os.reference_market_data.quote_pack_migration import migrate_quote_files
from futures_agent_os.reference_market_data.tq_retention import retain_tq_quote_data
from futures_agent_os.shared_kernel import EntityId, RecordedAt, SchemaVersion


NOW = datetime.now(UTC)
OLD = NOW - timedelta(days=10)


def _dataset(index: int, *, at: datetime = NOW, upstream: tuple[EntityId, ...] = ()) -> StoredDataset:
    content = (f'{{"quote":{index},"instrument":"SHFE.ag2612","last_price":"102.30"}}').encode()
    recorded = RecordedAt(at)
    manifest = DatasetManifest(
        dataset_id=EntityId.new("dataset"),
        layer=DatasetLayer.RAW,
        object_uri=f"local://objects/{sha256_digest(content)}",
        content_hash=sha256_digest(content),
        schema_name="test_quote",
        schema_version=SchemaVersion(1, 0),
        coverage=TimeCoverage(recorded, recorded),
        instrument_universe=("SHFE.ag2612",),
        provenance=SourceProvenance("test", "test://quotes", recorded),
        license=LicenseTerms("test", "simulation", "7d", "no redistribution", "local"),
        as_of=recorded,
        ingested_at=recorded,
        quality=QualityReport(DataQualityLevel.Q2_RESEARCH, "test", recorded),
        revision=RevisionInfo(1, "test", recorded),
        upstream_manifest_ids=upstream,
    )
    return StoredDataset(manifest, content)


def test_sealed_and_active_records_reopen_without_optin_and_preserve_full_bytes(tmp_path: Path) -> None:
    datasets = [_dataset(i) for i in range(270)]
    for dataset in datasets:
        LocalFileDataStore(tmp_path, DatasetLayer.RAW, packed_quotes=True).put(dataset)
    with sqlite3.connect(tmp_path / quote_packs.PACK_DATABASE) as connection:
        assert connection.execute("SELECT count(*) FROM batches").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM records WHERE batch IS NULL").fetchone()[0] == 14
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not list((tmp_path / "objects").iterdir())
    for dataset in datasets:
        assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(dataset.manifest.dataset_id) == dataset


def test_concurrent_mixed_mode_conflicting_writers_have_one_immutable_winner(tmp_path: Path) -> None:
    original = _dataset(0)
    alternative = StoredDataset(
        replace(original.manifest, quality=replace(original.manifest.quality, summary="different")), original.content
    )

    def write(i: int) -> StoredDataset | None:
        dataset = original if i % 2 else alternative
        try:
            LocalFileDataStore(tmp_path, DatasetLayer.RAW, packed_quotes=i % 3 == 0).put(dataset)
            return dataset
        except ValueError as error:
            assert "immutable dataset_id" in str(error)
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(32)))
    winner = LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(original.manifest.dataset_id)
    assert all(item is None or item == winner for item in results)
    assert any(item is None for item in results)


def test_crash_before_seal_commit_rolls_back_and_retry_is_idempotent(tmp_path: Path, monkeypatch) -> None:
    datasets = [_dataset(i) for i in range(256)]
    store = LocalFileDataStore(tmp_path, DatasetLayer.RAW, packed_quotes=True)
    for dataset in datasets[:-1]:
        store.put(dataset)
    real_seal = quote_packs._seal

    def crash(connection, *, force=False):
        real_seal(connection, force=force)
        raise OSError("injected before transaction commit")

    monkeypatch.setattr(quote_packs, "_seal", crash)
    with pytest.raises(OSError, match="injected"):
        store.put(datasets[-1])
    with sqlite3.connect(tmp_path / quote_packs.PACK_DATABASE) as connection:
        assert connection.execute("SELECT count(*) FROM records").fetchone()[0] == 255
        assert connection.execute("SELECT count(*) FROM batches").fetchone()[0] == 0
    monkeypatch.setattr(quote_packs, "_seal", real_seal)
    store.put(datasets[-1])
    store.put(datasets[-1])
    for dataset in datasets:
        assert store.get(dataset.manifest.dataset_id) == dataset


def test_retention_crosses_both_layouts_and_partial_batch_expiration(tmp_path: Path) -> None:
    old = [_dataset(i, at=OLD) for i in range(270)]
    for dataset in old:
        quote_packs.put_packed(tmp_path, dataset, physical_ns=int(OLD.timestamp() * 1e9))
    legacy_child = _dataset(300, upstream=(old[0].manifest.dataset_id,))
    LocalFileDataStore(tmp_path, DatasetLayer.RAW).put(legacy_child)
    dry = retain_tq_quote_data(tmp_path, now=NOW, progress=lambda _: None)
    assert dry.packed_records_expired == 269 and dry.packed_records_deleted == 0
    result = retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None)
    assert result.packed_records_deleted == 269
    assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(old[0].manifest.dataset_id) == old[0]
    with pytest.raises(FileNotFoundError):
        LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(old[1].manifest.dataset_id)
    assert retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None).packed_records_deleted == 0


def test_newly_published_backfill_keeps_physical_time_retention_guard(tmp_path: Path) -> None:
    dataset = _dataset(0, at=OLD)
    LocalFileDataStore(tmp_path, DatasetLayer.RAW, packed_quotes=True).put(dataset)
    assert retain_tq_quote_data(tmp_path, now=NOW, apply=True, progress=lambda _: None).packed_records_deleted == 0


def test_migration_dryrun_copy_and_verified_removal_preserve_shared_objects(tmp_path: Path) -> None:
    first = _dataset(0)
    second = StoredDataset(replace(first.manifest, dataset_id=EntityId.new("dataset")), first.content)
    for dataset in (first, second):
        LocalFileDataStore(tmp_path, DatasetLayer.RAW).put(dataset)
    (tmp_path / "manifests" / "normalized_pit").mkdir()
    assert migrate_quote_files(tmp_path, limit=1).selected == 1
    assert not (tmp_path / quote_packs.PACK_DATABASE).exists()
    assert migrate_quote_files(tmp_path, apply=True, limit=1).verified == 1
    assert len(list((tmp_path / "manifests" / "raw").iterdir())) == 2
    result = migrate_quote_files(tmp_path, apply=True, remove_source=True, limit=1)
    assert result.manifests_removed == 1 and result.objects_removed == 0
    result = migrate_quote_files(tmp_path, apply=True, remove_source=True, limit=1)
    assert result.manifests_removed == 1 and result.objects_removed == 1
    for dataset in (first, second):
        assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(dataset.manifest.dataset_id) == dataset


def test_migration_failure_never_unlinks_unverified_source(tmp_path: Path, monkeypatch) -> None:
    dataset = _dataset(0)
    LocalFileDataStore(tmp_path, DatasetLayer.RAW).put(dataset)
    (tmp_path / "manifests" / "normalized_pit").mkdir()
    import futures_agent_os.reference_market_data.quote_pack_migration as migration

    def fail(*args, **kwargs):
        raise OSError("readback unavailable")

    monkeypatch.setattr(migration, "get_packed", fail)
    with pytest.raises(OSError, match="readback"):
        migrate_quote_files(tmp_path, apply=True, remove_source=True)
    assert (tmp_path / "manifests" / "raw" / f"{dataset.manifest.dataset_id}.json").exists()
    assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(dataset.manifest.dataset_id) == dataset


@pytest.mark.parametrize("layer", list(DatasetLayer))
def test_legacy_readonly_roots_need_no_lock_creation_or_write_access(tmp_path: Path, layer: DatasetLayer) -> None:
    original = _dataset(0)
    derived = layer in {DatasetLayer.FEATURE_SNAPSHOT, DatasetLayer.DATASET, DatasetLayer.ARTIFACT}
    dataset = StoredDataset(
        replace(
            original.manifest,
            layer=layer,
            generated_by="test" if derived else None,
            upstream_manifest_ids=(EntityId.new("dataset"),) if derived else (),
        ),
        original.content,
    )
    store = LocalFileDataStore(tmp_path, layer)
    store.put(dataset)
    lock = tmp_path / ".tq-retention.lock"
    if lock.exists():
        lock.chmod(0o400)
    else:
        # Derived/artifact IO should not participate in quote maintenance.
        assert layer not in {DatasetLayer.RAW, DatasetLayer.NORMALIZED_PIT}
    tmp_path.chmod(0o555)
    try:
        assert store.get(dataset.manifest.dataset_id) == dataset
    finally:
        tmp_path.chmod(0o755)
    if lock.exists():
        lock.unlink()
    tmp_path.chmod(0o555)
    try:
        assert store.get(dataset.manifest.dataset_id) == dataset
        assert not lock.exists()
    finally:
        tmp_path.chmod(0o755)


def test_packed_readonly_database_and_root_reopen_without_writes(tmp_path: Path) -> None:
    dataset = _dataset(0)
    LocalFileDataStore(tmp_path, DatasetLayer.RAW, packed_quotes=True).put(dataset)
    database = tmp_path / quote_packs.PACK_DATABASE
    database.chmod(0o444)
    lock = tmp_path / ".tq-retention.lock"
    lock.chmod(0o400)
    tmp_path.chmod(0o555)
    try:
        assert LocalFileDataStore(tmp_path, DatasetLayer.RAW).get(dataset.manifest.dataset_id) == dataset
        assert not (tmp_path / f"{quote_packs.PACK_DATABASE}-journal").exists()
    finally:
        tmp_path.chmod(0o755)
        database.chmod(0o644)
