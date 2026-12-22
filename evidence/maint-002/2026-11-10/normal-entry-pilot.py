from pathlib import Path
import os
import json
import time
from futures_agent_os.reference_market_data.data_lake import (
    LocalFileDataStore,
    DatasetLayer,
)
from futures_agent_os.reference_market_data.quote_packs import seal_packed

root = Path(".runtime/grok-tq-data")
target = Path(".runtime/maint002/pilot").resolve()
items = {}


def add(layer, id):
    key = (layer, id)
    if key in items:
        return
    from futures_agent_os.shared_kernel import EntityId

    d = LocalFileDataStore(root, DatasetLayer(layer)).get(EntityId.parse(id))
    items[key] = d
    for a in d.manifest.upstream_manifest_ids:
        for layer in ("raw", "normalized_pit"):
            if (root / "manifests" / layer / f"{a}.json").exists():
                add(layer, str(a))
                break


for i, e in enumerate(os.scandir(root / "manifests/normalized_pit")):
    if e.name.endswith(".json"):
        add("normalized_pit", e.name[:-5])
    if i >= 1023:
        break
before = sum(
    (root / "manifests" / layer / f"{id}.json").stat().st_blocks * 512
    + (root / "objects" / d.manifest.content_hash[7:]).stat().st_blocks * 512
    for (layer, id), d in items.items()
)
t = time.perf_counter()
for (layer, id), d in items.items():
    LocalFileDataStore(target, DatasetLayer(layer), packed_quotes=True).put(d)
write = time.perf_counter() - t
seal_packed(target)
t = time.perf_counter()
for (layer, id), d in items.items():
    assert LocalFileDataStore(target, DatasetLayer(layer)).get(d.manifest.dataset_id) == d
read = time.perf_counter() - t
print(
    json.dumps(
        {
            "records": len(items),
            "original_allocated_bytes": before,
            "packed_allocated_bytes": sum(p.stat().st_blocks * 512 for p in target.iterdir() if p.is_file()),
            "write_seconds": write,
            "read_seconds": read,
            "all_records_equal": True,
            "live_data_modified": False,
        },
        indent=2,
    )
)
