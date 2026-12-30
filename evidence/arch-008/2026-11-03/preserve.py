"""Copy a bounded recent AG Q4 reference closure locally; no production deletion."""

import hashlib
import heapq
import json
import os
import re
from datetime import datetime, UTC, timedelta
from pathlib import Path
import shutil

root = Path(".runtime/grok-tq-data")
dest = Path(".runtime/arch008-private/2026-11-03/market-preserved")
latest = heapq.nlargest(40, os.scandir(root / "manifests/normalized_pit"), key=lambda x: x.stat().st_mtime)
selected = []
for entry in latest:
    v = json.loads(Path(entry.path).read_text())
    if v["instrument_universe"] == ["SHFE.AG2612"] and v["quality"]["level"] == "Q4_EXECUTION":
        selected = [v["dataset_id"]]
        break
assert selected, "no recent exact AG Q4 found"
seen = set()
entries = []
queue = list(selected)
while queue:
    ident = queue.pop()
    if ident in seen:
        continue
    assert len(seen) < 100, "bounded closure exceeded"
    seen.add(ident)
    matches = [
        p for layer in ["raw", "normalized_pit"] if (p := root / "manifests" / layer / (ident + ".json")).exists()
    ]
    assert len(matches) == 1
    p = matches[0]
    v = json.loads(p.read_text())
    h = v["content_hash"].removeprefix("sha256:")
    obj = root / "objects" / h
    data = obj.read_bytes()
    assert hashlib.sha256(data).hexdigest() == h
    for src in [p, obj]:
        dst = dest / src.relative_to(root)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        assert dst.read_bytes() == src.read_bytes()
    queue.extend(v["upstream_manifest_ids"])
    entries.append(
        {
            "dataset_id": ident,
            "layer": v["layer"],
            "source_path": str(p),
            "object_path": str(obj),
            "copied_manifest_path": str(dest / p.relative_to(root)),
            "copied_object_path": str(dest / obj.relative_to(root)),
            "ingested_at": v["ingested_at"],
            "coverage": v["coverage"],
            "license": v["license"],
            "verified_object_digest_match": True,
            "bytes": len(data),
            "upstream_manifest_ids": v["upstream_manifest_ids"],
        }
    )
now = datetime.now(UTC)
record = {
    "preserved_at": now.isoformat(),
    "selection": "latest exact AG Q4 among40 newest normalized manifests",
    "scope": "BOUNDED_PARTIAL_SAMPLE_NOT_FULL_DAY",
    "selected": selected,
    "closure_count": len(entries),
    "objects_and_manifests_copied": True,
    "reference_closure_check": "PASS_MANIFEST_ANCESTRY_AND_OBJECT_DIGEST",
    "destination": str(dest.resolve()),
    "earliest_sample_expires_at": (
        min(datetime.fromisoformat(x["ingested_at"].replace("Z", "+00:00")) for x in entries) + timedelta(days=7)
    ).isoformat(),
    "entries": entries,
    "full_window_preservation": "PENDING",
    "production_retention_modified": False,
    "license_boundary": "LOCAL_ONLY; no market objects placed in public evidence",
}
(dest.parent / "preservation-raw.json").write_text(json.dumps(record, indent=2) + "\n")
Path("evidence/arch-008/2026-11-03/preservation.json").write_text(
    re.sub(r"[0-9a-f]{64}", lambda m: m.group()[:12] + "…", json.dumps(record, indent=2)) + "\n"
)
print("preserved", len(entries), "manifests and objects", sum(x["bytes"] for x in entries), "object bytes")
