from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace
import runpy
import json
from futures_agent_os.reference_market_data import (
    LocalFileDataStore,
    DatasetLayer,
    StoredDataset,
    dataset_manifest_sha256,
)
from futures_agent_os.reference_market_data.quote_packs import seal_packed

f = runpy.run_path("tests/contract/test_tq_retention.py")
m = f["_manifest"]
old = f["OLD"]
with TemporaryDirectory() as d:
    p = Path(d)
    a = m(DatasetLayer.RAW, b"same bytes", old)
    b = m(DatasetLayer.RAW, b"same bytes", old)
    legacy = LocalFileDataStore(p, a.layer)
    packed = LocalFileDataStore(p, a.layer, packed_quotes=True)
    legacy.put(StoredDataset(a, b"same bytes"))
    packed.put(StoredDataset(a, b"same bytes"))
    assert not (p / "quote-packs.sqlite3").exists()
    packed.put(StoredDataset(b, b"same bytes"))
    legacy.put(StoredDataset(b, b"same bytes"))
    seal_packed(p)
    for x in (a, b):
        got = legacy.get(x.dataset_id)
        assert got == StoredDataset(x, b"same bytes")
        assert dataset_manifest_sha256(got.manifest) == dataset_manifest_sha256(x)
    for store in (legacy, packed):
        for x in (a, b):
            try:
                store.put(StoredDataset(replace(x, object_uri="local://conflicting"), b"same bytes"))
            except ValueError:
                pass
            else:
                raise AssertionError("immutable conflict accepted")
    print(
        json.dumps(
            {
                "legacy_retry_keeps_representation": True,
                "packed_retry_via_legacy": True,
                "shared_content_distinct_ids": True,
                "full_manifest_hash_preserved": True,
                "cross_mode_conflicts_rejected": True,
            }
        )
    )
