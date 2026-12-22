from pathlib import Path
from tempfile import TemporaryDirectory
import hashlib
import json
import os
import runpy
from futures_agent_os.reference_market_data import DatasetLayer, LocalFileDataStore, StoredDataset
from futures_agent_os.reference_market_data.quote_packs import PACK_DATABASE

fixture = runpy.run_path("tests/contract/test_data_lake_contracts.py")
results = []


def snapshot(root):
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in root.rglob("*")
        if p.is_file()
    }


for layer in DatasetLayer:
    for packed in [False, True] if layer in {DatasetLayer.RAW, DatasetLayer.NORMALIZED_PIT} else [False]:
        for keep_lock in (False, True):
            with TemporaryDirectory() as directory:
                root = Path(directory)
                manifest = fixture["_manifest"](layer, content=b"readonly evidence")
                expected = StoredDataset(manifest, b"readonly evidence")
                store = LocalFileDataStore(root, layer, packed_quotes=packed)
                store.put(expected)
                lock = root / ".tq-retention.lock"
                if layer not in {DatasetLayer.RAW, DatasetLayer.NORMALIZED_PIT}:
                    assert not lock.exists()
                if lock.exists():
                    if keep_lock:
                        lock.chmod(0o400)
                    else:
                        lock.unlink()
                database = root / PACK_DATABASE
                if database.exists():
                    database.chmod(0o444)
                root.chmod(0o555)
                before = snapshot(root)
                try:
                    assert LocalFileDataStore(root, layer).get(manifest.dataset_id) == expected
                    assert snapshot(root) == before
                finally:
                    root.chmod(0o755)
                    if database.exists():
                        database.chmod(0o644)
                results.append(
                    {
                        "layer": layer.value,
                        "packed": packed,
                        "existing_lock": keep_lock,
                        "equal_and_no_file_changes": True,
                    }
                )
print(json.dumps({"uid": os.getuid(), "cases": results}))
