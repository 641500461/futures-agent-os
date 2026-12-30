import json
import sqlite3
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.reference_market_data import DatasetLayer, LocalFileDataStore
from futures_agent_os.reference_market_data.quote_packs import PACK_DATABASE
from futures_agent_os.shared_kernel import EntityId

root = Path(".runtime/grok-tq-data").resolve()
engine = create_engine("postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp")
with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
    c.execute(text("SET TRANSACTION READ ONLY"))
    events = [
        dict(r)
        for r in c.execute(
            text("""SELECT DISTINCT ON (instrument) snapshot_id,instrument,event_time,processed_at
        FROM fao.grok_simulation_market_event WHERE status='CONSUMED'
        AND processed_at>='2026-11-10T13:30:00+08:00' ORDER BY instrument,processed_at DESC""")
        ).mappings()
    ]
    c.rollback()
engine.dispose()
with sqlite3.connect(root.as_uri() + "/" + PACK_DATABASE + "?mode=ro", uri=True) as db:
    counts = dict(db.execute("SELECT layer,count(*) FROM records GROUP BY layer"))
    keys = db.execute(
        "SELECT layer,id FROM records WHERE batch IS NULL UNION ALL SELECT layer,id FROM records WHERE batch IN (SELECT id FROM batches ORDER BY id DESC LIMIT 6)"
    ).fetchall()
matched = {}
checked = 0
for layer, dataset_id in keys:
    dataset = LocalFileDataStore(root, DatasetLayer(layer)).get(EntityId.parse(dataset_id))
    checked += 1
    if dataset.manifest.schema_name != "tqsdk_quote_q4_window":
        continue
    snapshot = EntityId.deterministic("market_snapshot", f"tqsdk-q4:{dataset.manifest.dataset_id}:EXECUTION")
    for event in events:
        if snapshot.value == event["snapshot_id"]:
            closure = []

            def follow(item):
                for upstream in item.manifest.upstream_manifest_ids:
                    for upstream_layer in (DatasetLayer.RAW, DatasetLayer.NORMALIZED_PIT):
                        try:
                            stored = LocalFileDataStore(root, upstream_layer).get(upstream)
                        except FileNotFoundError:
                            continue
                        closure.append(str(upstream))
                        follow(stored)
                        break
                    else:
                        raise ValueError("missing ancestor")

            follow(dataset)
            matched[event["instrument"]] = {
                "snapshot_id": str(snapshot.value),
                "manifest_id": dataset_id,
                "as_of": str(dataset.manifest.as_of.value),
                "ancestors_read": len(set(closure)),
            }
result = {
    "events": events,
    "records_by_layer": counts,
    "normal_get_records_checked": checked,
    "matched_live_consumed_q4": matched,
    "both_instruments_verified": {"SHFE.AG2612", "SHFE.AU2612"}.issubset(matched),
    "packed_bytes": (root / PACK_DATABASE).stat().st_size,
}
print(json.dumps(result, default=str, indent=2))
