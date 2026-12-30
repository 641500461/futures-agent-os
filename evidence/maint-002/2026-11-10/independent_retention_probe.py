from pathlib import Path
from tempfile import TemporaryDirectory
import runpy
import sqlite3
import json
from futures_agent_os.reference_market_data import LocalFileDataStore, DatasetLayer, StoredDataset
from futures_agent_os.reference_market_data.quote_packs import seal_packed, PACK_DATABASE
from futures_agent_os.reference_market_data.tq_retention import retain_tq_quote_data
import futures_agent_os.reference_market_data.quote_packs as packs

packs.time.time_ns = lambda: 1
f = runpy.run_path("tests/contract/test_tq_retention.py")
m = f["_manifest"]
now = f["NOW"]
old = f["OLD"]
recent = f["RECENT"]
results = {}
with TemporaryDirectory() as d:
    p = Path(d)
    raw = m(DatasetLayer.RAW, b"ancestor", old)
    LocalFileDataStore(p, DatasetLayer.RAW, packed_quotes=True).put(StoredDataset(raw, b"ancestor"))
    q = m(DatasetLayer.NORMALIZED_PIT, b"recent", recent, upstream=(raw.dataset_id,))
    f["_put"](p, q, b"recent")
    expired = []
    for i in range(520):
        b = f"expired-{i}".encode()
        x = m(DatasetLayer.RAW, b, old)
        LocalFileDataStore(p, DatasetLayer.RAW, packed_quotes=True).put(StoredDataset(x, b))
        expired.append(x)
    seal_packed(p)
    report = retain_tq_quote_data(p, now=now, apply=True, progress=lambda _: None)
    assert LocalFileDataStore(p, DatasetLayer.RAW).get(raw.dataset_id) == StoredDataset(raw, b"ancestor")
    assert LocalFileDataStore(p, DatasetLayer.NORMALIZED_PIT).get(q.dataset_id) == StoredDataset(q, b"recent")
    for x in expired:
        try:
            LocalFileDataStore(p, DatasetLayer.RAW).get(x.dataset_id)
        except FileNotFoundError:
            pass
        else:
            raise AssertionError("expired survives")
    assert sqlite3.connect(p / PACK_DATABASE).execute("PRAGMA integrity_check").fetchone() == ("ok",)
    repeated = retain_tq_quote_data(p, now=now, apply=True, progress=lambda _: None)
    assert repeated.packed_records_deleted == 0
    results["legacy_child_packed_ancestor_batch_rewrite_repeat"] = {
        "passed": True,
        "deleted": report.packed_records_deleted,
    }
with TemporaryDirectory() as d:
    p = Path(d)
    raw = m(DatasetLayer.RAW, b"legacy ancestor", old)
    f["_put"](p, raw, b"legacy ancestor")
    q = m(DatasetLayer.NORMALIZED_PIT, b"packed child", recent, upstream=(raw.dataset_id,))
    LocalFileDataStore(p, q.layer, packed_quotes=True).put(StoredDataset(q, b"packed child"))
    report = retain_tq_quote_data(p, now=now, apply=True, progress=lambda _: None)
    assert LocalFileDataStore(p, raw.layer).get(raw.dataset_id) == StoredDataset(raw, b"legacy ancestor")
    results["packed_child_legacy_ancestor"] = {"passed": True, "pinned": report.pinned_ancestor_manifests}
print(json.dumps(results))
