from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import runpy
import json
import sqlite3
from futures_agent_os.reference_market_data import LocalFileDataStore, DatasetLayer, StoredDataset
from futures_agent_os.reference_market_data.quote_packs import PACK_DATABASE

f = runpy.run_path("tests/contract/test_tq_retention.py")
m = f["_manifest"]
old = f["OLD"]
with TemporaryDirectory() as d:
    p = Path(d)
    samples = []
    for i in range(255):
        c = str(i).encode()
        x = m(DatasetLayer.RAW, c, old)
        LocalFileDataStore(p, x.layer, packed_quotes=True).put(StoredDataset(x, c))
        samples.append((x, c))
    script = """import os,sys,runpy\nfrom pathlib import Path\nfrom futures_agent_os.reference_market_data import *\nimport futures_agent_os.reference_market_data.quote_packs as p\nf=runpy.run_path('tests/contract/test_tq_retention.py'); c=b'crash';m=f['_manifest'](DatasetLayer.RAW,c,f['OLD'])\noriginal=p._seal\ndef die(conn,**kw):\n original(conn,**kw)\n os._exit(71)\np._seal=die\nLocalFileDataStore(Path(sys.argv[1]),DatasetLayer.RAW,packed_quotes=True).put(StoredDataset(m,c))\n"""
    child = subprocess.run([sys.executable, "-c", script, d])
    assert child.returncode == 71
    for x, c in samples:
        assert LocalFileDataStore(p, x.layer).get(x.dataset_id) == StoredDataset(x, c)
    with sqlite3.connect(p / PACK_DATABASE) as db:
        assert db.execute("SELECT count(*) FROM records").fetchone() == (255,)
        assert db.execute("SELECT count(*) FROM batches").fetchone() == (0,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    print(
        json.dumps({"abrupt_os_exit_before_seal_commit": True, "reopened_prior_records": 255, "sqlite_integrity": "ok"})
    )
