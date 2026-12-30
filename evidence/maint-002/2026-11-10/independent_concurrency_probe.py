from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import runpy
import sqlite3
import json
from unittest.mock import patch
from futures_agent_os.reference_market_data import LocalFileDataStore, DatasetLayer, StoredDataset
import futures_agent_os.reference_market_data.quote_packs as packs

f = runpy.run_path("tests/contract/test_tq_retention.py")
m = f["_manifest"]
old = f["OLD"]
results = {}
with TemporaryDirectory() as d:
    p = Path(d)
    a = m(DatasetLayer.RAW, b"a", old)
    b = replace(a, provenance=replace(a.provenance, source_name="conflict"))

    def write(i):
        candidate = a if i % 2 else b
        try:
            LocalFileDataStore(p, DatasetLayer.RAW, packed_quotes=i % 2 == 1).put(StoredDataset(candidate, b"a"))
            return candidate.provenance.source_name
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=12) as ex:
        outcomes = list(ex.map(write, range(60)))
    assert len(set(x for x in outcomes if x is not None)) == 1
    final = LocalFileDataStore(p, DatasetLayer.RAW).get(a.dataset_id)
    assert final.manifest.provenance.source_name == next(x for x in outcomes if x is not None)
    results["mixed_layout_conflicting_id_one_winner"] = True
with TemporaryDirectory() as d:
    p = Path(d)
    items = []
    for i in range(255):
        c = str(i).encode()
        x = m(DatasetLayer.RAW, c, old)
        LocalFileDataStore(p, x.layer, packed_quotes=True).put(StoredDataset(x, c))
        items.append((x, c))
    c = b"last"
    x = m(DatasetLayer.RAW, c, old)
    original = packs._seal

    def fail(conn, **kwargs):
        original(conn, **kwargs)
        raise RuntimeError("simulate process failure before commit")

    with patch.object(packs, "_seal", fail):
        try:
            LocalFileDataStore(p, x.layer, packed_quotes=True).put(StoredDataset(x, c))
        except RuntimeError:
            pass
        else:
            raise AssertionError("injection missing")
    for prev, content in items:
        assert LocalFileDataStore(p, prev.layer).get(prev.dataset_id) == StoredDataset(prev, content)
    with sqlite3.connect(p / packs.PACK_DATABASE) as db:
        assert db.execute("SELECT count(*) FROM records").fetchone() == (255,)
        assert db.execute("SELECT count(*) FROM batches").fetchone() == (0,)
    LocalFileDataStore(p, x.layer, packed_quotes=True).put(StoredDataset(x, c))
    assert LocalFileDataStore(p, x.layer).get(x.dataset_id) == StoredDataset(x, c)
    with sqlite3.connect(p / packs.PACK_DATABASE) as db:
        assert db.execute("SELECT count(*) FROM records").fetchone() == (256,)
        assert db.execute("SELECT count(*) FROM batches").fetchone() == (1,)
    results["seal_failure_atomic_rollback_and_retry"] = True
print(json.dumps(results))
