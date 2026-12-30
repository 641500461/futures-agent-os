"""Local immutable captures and passive receipts only; no SDK, SQL or process control."""

from pathlib import Path
from datetime import UTC, datetime
import hashlib
import json
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from futures_agent_os.reference_market_data import DatasetLayer, LocalFileDataStore
from futures_agent_os.adapters.tqsdk_research_bars import validate_grant
from futures_agent_os.adapters.tqsdk_research_bar_worker import validate_config, preflight
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest

ROOT = Path("/Users/qiu/work/futures-agent-os")
base = ROOT / ".runtime/arch008-minute-bars"
out = ROOT / "evidence/arch-008/2026-11-18/instrument-release/independent-review"


def read(p):
    return json.loads(Path(p).read_text())


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


cfg = read(base / "worker-config.json")
pilot = read(base / "pilot-config.json")
old = read(ROOT / ".runtime/maint004/installed.json")
now = datetime.now(UTC)
validate_config(cfg, now)
assert [t["instrument"] for t in cfg["targets"]] == ["DCE.LH2701", "DCE.I2701"]
assert all(t["durations_seconds"] == [60, 300] for t in cfg["targets"])
assert cfg["effective_until"] == "2026-12-11T00:00:00+08:00"
assert cfg["root"] == pilot["research_bars"]["root"] and pilot["instruments"] == old["instruments"]
assert {k: v for k, v in old.items() if k not in ["binding_version", "config_version", "research_bars"]} == {
    k: v for k, v in pilot.items() if k not in ["binding_version", "config_version", "research_bars"]
}
assert pilot["binding_version"] == old["binding_version"] + 1
calendar = read(base / "calendar.json")
assert sha(base / "calendar.json") == cfg["targets"][0]["calendar_sha256"] == cfg["targets"][1]["calendar_sha256"]
# This is intentionally a closed source interval, not quote/current execution readiness.
closed = datetime.fromisoformat("2026-11-18T20:20:00+08:00")
assert all(preflight(t, closed) is False for t in cfg["targets"])
summary = []
for f in sorted((base / "datasets/manifests/normalized_pit").glob("*.json")):
    m = read(f)
    stored = LocalFileDataStore(base / "datasets", DatasetLayer.NORMALIZED_PIT).get(EntityId.parse(m["dataset_id"]))
    p = json.loads(stored.content)
    assert len(p["bars"]) == 80 and p["schema_version"] == "tqsdk-research-bars/2"
    assert stored.manifest.instrument_universe == (p["instrument"],)
    assert validate_grant(p["grant"], now, instrument=p["instrument"]) == p["grant_sha256"]
    assert (
        "SIMULATION_DECISION" in p["grant"]["allowed_uses"] and "SIMULATION_EXECUTION" not in p["grant"]["allowed_uses"]
    )
    assert stored.manifest.quality.level.value == "Q2_RESEARCH"
    acq = RecordedAt.parse(p["acquired_at"]).value
    assert all(RecordedAt.parse(r["end"]).value < acq for r in p["bars"])
    assert p["duration_seconds"] in [60, 300] and p["instrument"] in pilot["instruments"]
    assert all(
        (RecordedAt.parse(r["end"]).value - RecordedAt.parse(r["start"]).value).total_seconds() == p["duration_seconds"]
        for r in p["bars"]
    )
    summary.append(
        {
            "dataset_id": m["dataset_id"],
            "instrument": p["instrument"],
            "cadence": p["duration_seconds"],
            "rows": len(p["bars"]),
            "last_end": p["bars"][-1]["end"],
            "acquired_at": p["acquired_at"],
            "manifest_file_sha256": sha(f),
            "source": p["source_ref"],
            "tick_retention": False,
        }
    )
assert {(s["instrument"], s["cadence"]) for s in summary} == {(i, n) for i in pilot["instruments"] for n in [60, 300]}
registry = read(ROOT / ".runtime/maint004/experts.json")
entry = registry["profiles"]["strategy"]
profile = ExpertProfile(**entry["config"])
identity = profile.payload()
proofs = []
for instrument in pilot["instruments"]:
    path = base / f"predeploy-strategy.{instrument}.private-receipt.json"
    receipt = read(path)
    s = read(base / f"predeploy-strategy.{instrument}.json")
    assert (
        receipt["profile"] == identity
        and receipt["profile_sha256"] == digest(identity)
        and receipt["budget"]["tokens"] == 32000
    )
    assert digest(receipt["input"]) == receipt["input_sha256"] == s["input_sha256"]
    replay = invoke(profile, receipt["input"], lambda _: receipt["provider_receipt"], profile_payload=identity)
    assert replay["status"] == "COMPLETED" and replay["output"] == receipt["output"]
    snap = receipt["input"]["snapshot"]
    scope = snap["research_only_delivery_verification"]
    assert scope["mode"] == "CLOSED_SOURCE_PHASE_RESEARCH_ONLY" and scope["can_create_orders_or_plans"] is False
    assert snap["expired"] and snap["execution_authority"] is False and snap["purpose"] == "RESEARCH"
    assert snap["research_data"]["bar_table"]["columns"][:2] == ["start", "end"]
    assert len(snap["research_data"]["bar_table"]["rows"]) == 24
    assert len(snap["research_bar_series"]["300"]["research_data"]["bar_table"]["rows"]) == 12
    proofs.append(
        {
            "instrument": instrument,
            "receipt_sha256": sha(path),
            "input_sha256": receipt["input_sha256"],
            "usage": receipt["provider_receipt"]["usage"],
            "decision": receipt["output"]["decision"],
            "status": receipt["status"],
            "passive_replay_status": replay["status"],
            "scope": scope,
            "source_bar_latest_end": {k: v["latest_end"] for k, v in s["bar_series"].items()},
            "natural_run": False,
        }
    )
result = {
    "status": "PASS_LOCAL_CAPTURES_CONFIG_AND_ACTUAL_RESEARCH_ONLY_DELIVERY",
    "config_hashes": {
        n: sha(base / n)
        for n in [
            "pilot-config.json",
            "worker-config.json",
            "calendar.json",
            "source-calendar-metadata.json",
            "source-use.json",
        ]
    },
    "datasets": summary,
    "provider_delivery_receipts": proofs,
    "new_provider_calls": 0,
    "SQL_calls": 0,
    "process_control": 0,
    "production_writes": 0,
}
(out / "source-config-probes.json").write_text(json.dumps(result, indent=2) + "\n")
print(out / "source-config-probes.json")
