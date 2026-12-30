from pathlib import Path
import json
import hashlib
import sqlite3
from sqlalchemy import create_engine, text
from futures_agent_os.reference_market_data import DatasetLayer, LocalFileDataStore
from futures_agent_os.reference_market_data.quote_packs import PACK_DATABASE
from futures_agent_os.shared_kernel import EntityId
from futures_agent_os.channel_gateway.operator_overview import overview

base = Path("evidence/maint-002/2026-11-10")
config = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
engine = create_engine("postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp")
view = overview(engine, config)
with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
    connection.execute(text("SET TRANSACTION READ ONLY"))
    events = [
        dict(row)
        for row in connection.execute(
            text(
                "SELECT DISTINCT ON (instrument) snapshot_id,instrument,event_time,processed_at FROM fao.grok_simulation_market_event WHERE status='CONSUMED' AND processed_at>='2026-11-10T13:30:00+08:00' ORDER BY instrument,processed_at DESC"
            )
        ).mappings()
    ]
    connection.rollback()
engine.dispose()
root = Path(".runtime/grok-tq-data").resolve()
with sqlite3.connect((root / PACK_DATABASE).as_uri() + "?mode=ro", uri=True) as connection:
    keys = connection.execute(
        "SELECT layer,id FROM records WHERE batch IS NULL UNION ALL SELECT layer,id FROM records WHERE batch IN (SELECT id FROM batches ORDER BY id DESC LIMIT 4)"
    ).fetchall()
matched = {}
for layer, key in keys:
    dataset = LocalFileDataStore(root, DatasetLayer(layer)).get(EntityId.parse(key))
    if dataset.manifest.schema_name != "tqsdk_quote_q4_window":
        continue
    snapshot = EntityId.deterministic("market_snapshot", f"tqsdk-q4:{key}:EXECUTION")
    for event in events:
        if snapshot.value != event["snapshot_id"]:
            continue
        ancestors = set()

        def follow(current):
            for upstream in current.manifest.upstream_manifest_ids:
                if str(upstream) in ancestors:
                    continue
                for candidate_layer in (DatasetLayer.RAW, DatasetLayer.NORMALIZED_PIT):
                    try:
                        ancestor = LocalFileDataStore(root, candidate_layer).get(upstream)
                    except FileNotFoundError:
                        continue
                    ancestors.add(str(upstream))
                    follow(ancestor)
                    break
                else:
                    raise AssertionError("missing upstream")

        follow(dataset)
        assert dataset.manifest.instrument_universe[0].upper() == event["instrument"].upper()
        matched[event["instrument"]] = {
            "event": event,
            "manifest_id": key,
            "as_of": dataset.manifest.as_of.value,
            "normal_get_full_ancestry_count": len(ancestors),
        }
assert set(matched) == {"SHFE.AG2612", "SHFE.AU2612"}, matched
review = json.loads((base / "independent-readonly-compatibility-review.json").read_text())
hashes = {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in review["source_sha256"]}
assert hashes == review["source_sha256"]
assert view["binding"]["producer"][0]["generation"] == 20
assert view["binding"]["producer"][0]["config_version"] == config["config_version"]
market = view["当前行情和门禁"]
assert market["service"][0]["status"] == "RUNNING"
assert market["control"][0]["paused"] is False and market["control"][0]["stop_fence_present"] is False
assert not market["open_outages_recent"]
assert view["有没有交易"]["historical_and_new_fills"]["historical_total"] == 2
assert view["有没有交易"]["lots_total"] == 0 and view["有没有交易"]["working_order_total"] == 0
result = {
    "overview_cutoff": view["snapshot"]["cutoff"],
    "read_only_overview": view["snapshot"],
    "producer": view["binding"]["producer"],
    "market": market,
    "business_counts": {
        k: view["有没有交易"][k] for k in ["historical_and_new_fills", "lots_total", "working_order_total"]
    },
    "matched_current_live_gold_silver": matched,
    "normal_get_records_checked": len(keys),
    "source_hash_matches_final_review": True,
    "legacy_manifests_now": sum(1 for p in (root / "manifests").rglob("*.json")),
    "legacy_objects_now": sum(1 for p in (root / "objects").iterdir()),
    "recent_provider_failure_preserved": view["最近在想什么"]["recent_technical_failures"][:1],
}
print(json.dumps(result, default=str, ensure_ascii=False, indent=2))
