import os
import json
import gzip
import hashlib
import tempfile
from pathlib import Path

base = Path(".runtime/grok-tq-data")
lo, hi = "2026-11-05T12:59", "2026-11-06T07:01"
records = []
blocks = 0
with tempfile.TemporaryDirectory() as tmp:
    for e in os.scandir(base / "manifests/raw"):
        if not e.name.endswith(".json"):
            continue
        with open(e.path, "rb") as f:
            m = f.read()
        if not (any(x in m for x in (b"2026-11-03", b"2026-11-04", b"2026-11-05"))):
            continue
        j = json.loads(m)
        t = j["coverage"]["end"]
        if not (
            (("2026-11-03T12:59" <= t < "2026-11-04T07:01") or ("2026-11-04T12:59" <= t < "2026-11-05T07:01"))
            and j["schema_name"] == "tqsdk_quote_raw"
            and j["instrument_universe"] in (["SHFE.AG2612"], ["SHFE.AU2612"])
        ):
            continue
        p = base / "objects" / j["content_hash"].split(":")[1]
        b = p.read_bytes()
        assert hashlib.sha256(b).hexdigest() == p.name
        records.append((("04" if t < "2026-11-04T07:01" else "05") + j["instrument_universe"][0], t, j["as_of"], m, b))
        blocks += (e.stat().st_blocks + p.stat().st_blocks) * 512
    records.sort()
    print("allocated", blocks, "rows", len(records))
    for name in sorted(set(r[0] for r in records)):
        rows = [r for r in records if r[0] == name]
        print(name, len(rows), rows[0][1], rows[-1][1], len(set(r[1][:16] for r in rows)))
        for i in [3, 4]:
            f = Path(tmp) / f"{name}-{i}.gz"
            with gzip.open(f, "wb", compresslevel=6) as out:
                for r in rows:
                    out.write(r[i] + b"\n")
            with gzip.open(f, "rb") as inp:
                for r in rows:
                    assert inp.readline() == r[i] + b"\n"
                assert inp.read() == b""
            print("compressed", i, f.stat().st_size)
