"""Bounded LOCAL_ONLY archive of sampled AG Q4 manifests and recursive objects."""

import hashlib
import json
import os
import tarfile
import time
from datetime import datetime, UTC
from pathlib import Path

root = Path(".runtime/grok-tq-data")
dest = Path(".runtime/arch008-private/2026-11-04")
base = Path("evidence/arch-008/2026-11-04")
start = datetime.fromisoformat("2026-11-03T20:55:00+08:00")
end = datetime.fromisoformat("2026-11-04T15:00:00+08:00")
rows = [json.loads(x) for x in Path("evidence/arch-008/2026-11-03/samples.jsonl").read_text().splitlines()]
target = {
    datetime.fromisoformat(r["quote"][0]["as_of"]).astimezone(UTC).isoformat().replace("+00:00", "Z")
    for r in rows
    if "quote" in r and start <= datetime.fromisoformat(r["observed_at"]) < end
}
found = {}
began = time.monotonic()
scanned = 0
for entry in os.scandir(root / "manifests/normalized_pit"):
    if time.monotonic() - began > 120:
        break
    scanned += 1
    # Filter file mtime before parsing older immutable manifests.
    if not start.timestamp() - 60 <= entry.stat().st_mtime <= end.timestamp() + 60:
        continue
    v = json.loads(Path(entry.path).read_text())
    if v["instrument_universe"] != ["SHFE.AG2612"] or v["quality"]["level"] != "Q4_EXECUTION":
        continue
    obj = root / "objects" / v["content_hash"].removeprefix("sha256:")
    data = json.loads(obj.read_bytes())
    at = data["as_of"]["recorded_at"]
    if at in target:
        found[at] = v["dataset_id"]
queue = list(found.values())
seen = set()
inventory = []
bytes_ = 0
with tarfile.open(dest / "sampled-market-closure.tar.gz", "w:gz") as archive:
    while queue:
        if len(seen) >= 10000 or bytes_ > 50 * 1024 * 1024:
            break
        ident = queue.pop()
        if ident in seen:
            continue
        seen.add(ident)
        paths = [
            p for layer in ["raw", "normalized_pit"] if (p := root / "manifests" / layer / (ident + ".json")).exists()
        ]
        assert len(paths) == 1
        p = paths[0]
        v = json.loads(p.read_text())
        obj = root / "objects" / v["content_hash"].removeprefix("sha256:")
        data = obj.read_bytes()
        assert "sha256:" + hashlib.sha256(data).hexdigest() == v["content_hash"]
        for f in [p, obj]:
            archive.add(f, arcname=str(f.relative_to(root)), recursive=False)
        bytes_ += len(data) + p.stat().st_size
        inventory.append(
            {
                "manifest_path": str(p),
                "dataset_id": ident,
                "object_path": str(obj),
                "content_hash": v["content_hash"],
                "ingested_at": v["ingested_at"],
                "upstream_manifest_ids": v["upstream_manifest_ids"],
            }
        )
        queue.extend(v["upstream_manifest_ids"])
record = {
    "preserved_at": datetime.now(UTC).isoformat(),
    "scope": "SAMPLED_Q4_REFERENCE_CLOSURE_NOT_ALL_TICKS",
    "target_distinct_quote_asofs": len(target),
    "matched_distinct_asofs": len(found),
    "unmatched_asofs": sorted(target - set(found)),
    "scan_seconds": time.monotonic() - began,
    "scanned_normalized_manifest_entries": scanned,
    "manifests_copied": len(seen),
    "source_logical_bytes": bytes_,
    "archive_path": str((dest / "sampled-market-closure.tar.gz").resolve()),
    "archive_bytes": (dest / "sampled-market-closure.tar.gz").stat().st_size,
    "closure_complete_for_matched": not queue,
    "full_stream_preserved": False,
    "retention_policy_changed": False,
    "license": "LOCAL_ONLY",
    "inventory": inventory,
}
(dest / "sampled-preservation-raw.json").write_text(json.dumps(record) + "\n")
record.pop("inventory")
(base / "preservation.json").write_text(json.dumps(record, indent=2) + "\n")
print(json.dumps(record, indent=2))
