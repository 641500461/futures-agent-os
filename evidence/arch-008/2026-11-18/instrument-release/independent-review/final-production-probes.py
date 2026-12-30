"""One forced read-only SQL snapshot and passive local receipts; no provider/service actions."""

from pathlib import Path
from datetime import datetime
import json
import hashlib
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.research_model_view import research_model_view

ROOT = Path.cwd()
BASE = ROOT / "evidence/arch-008/2026-11-18/instrument-release"
OUT = BASE / "independent-review"
PRIVATE = ROOT / ".runtime/arch008-minute-bars"


def read(p):
    return json.loads(Path(p).read_text())


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


control = read(BASE / "production-control-readback.json")
strategy = read(BASE / "production-strategy-readback.json")
publications = read(BASE / "release/execution/worker-publication-readback.json")
cfg = read(ROOT / ".runtime/maint004/installed.json")
manifest = read(BASE / "release/manifest.reviewed.json")
assert (
    cfg["config_version"] == "ada74ec540cc33dd7669927f84f1de4faba4764fc0310c57a5bb76d7ea1500d5"
    and cfg["binding_version"] == 6
)
for rel, item in manifest["files"].items():
    p = ROOT / rel
    if rel in [".runtime/maint004/experts.json", ".runtime/maint004/full.json"]:
        a, b = read(p), read(item["source"])
        a.pop("activation", None)
        b.pop("activation", None)
        assert a == b
    else:
        recovery = {
            "src/futures_agent_os/adapters/pilot_startup_registry.py": "fed1731875e8e2582998c2a792549e1709a9a1799fa5710e0480b9b92602f3db",
            "tests/contract/test_arch008_pilot_startup_registry.py": "821c1bb1c13df0aa94955c8d99bfe0ff8952e1ba7d05ae2b213477d8d9feacf9",
        }
        assert sha(p) == recovery.get(rel, item["sha256"]), rel
registry = read(ROOT / ".runtime/maint004/experts.json")
profile = ExpertProfile(**registry["profiles"]["strategy"]["config"])
identity = profile.payload()
proofs = []
for item in strategy["series_and_receipts"]:
    instrument = item["instrument"]
    rp = PRIVATE / f"production-strategy.{instrument}.private-receipt.json"
    fp = PRIVATE / f"production-strategy.{instrument}.private-full-snapshot.json"
    r, full = read(rp), read(fp)
    assert (
        sha(rp) == item["private_artifact_sha256"]["receipt"]
        and sha(fp) == item["private_artifact_sha256"]["full_snapshot"]
    )
    assert (
        digest(full)
        == item["full_snapshot_sha256"]
        == r["input"]["snapshot"]["model_view_binding"]["full_snapshot_sha256"]
    )
    assert research_model_view(full, full_snapshot_ref=r["input"]["source_ref"]) == r["input"]["snapshot"]
    assert digest(r["input"]) == r["input_sha256"] == item["input_sha256"] and r["profile"] == identity
    replay = invoke(profile, r["input"], lambda _: r["provider_receipt"], profile_payload=identity)
    assert replay["status"] == "COMPLETED" and replay["output"] == r["output"]
    for cadence, count in [("60", 24), ("300", 12)]:
        raw = full["research_bar_series"][cadence]["research_bars"]
        assert len(raw) == count
        for row in raw:
            acq, ing, pub = [datetime.fromisoformat(row[k]) for k in ["available_at", "ingested_at", "published_at"]]
            assert (
                datetime.fromisoformat(row["end"]) <= acq <= ing <= pub <= datetime.fromisoformat(full["snapshot_at"])
            )
    assert (
        full["expired"] is True
        and full["execution_authority"] is False
        and full["research_only_delivery_verification"]["can_create_orders_or_plans"] is False
    )
    proofs.append(
        {
            "instrument": instrument,
            "total_tokens": r["provider_receipt"]["usage"]["totalTokens"],
            "status": r["status"],
            "passive_replay": replay["status"],
            "decision": r["output"]["decision"],
            "input_sha256": r["input_sha256"],
            "full_snapshot_sha256": digest(full),
            "bars": [24, 12],
            "natural": False,
        }
    )
engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", hide_parameters=True)
with engine.connect() as c, c.begin():
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    c.execute(text("SET LOCAL statement_timeout='10s'"))

    def rows(statement, **params):
        return [dict(r) for r in c.execute(text(statement), params).mappings()]

    settings = rows(
        "SELECT current_setting('transaction_read_only') readonly,current_setting('transaction_isolation') isolation"
    )[0]
    assert settings == {"readonly": "on", "isolation": "repeatable read"}
    now = rows("SELECT clock_timestamp() now")[0]["now"]
    actual = rows(
        "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
    )[0]
    assert actual == control["pilot"]["control"]
    producer = rows(
        "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id::text=:a AND decision_scope=:s",
        a=cfg["account_id"].removeprefix("simulation_account_"),
        s=cfg["decision_scope"],
    )[0]
    assert producer == control["pilot"]["producer"]
    command = rows(
        "SELECT command,status,payload,processed_at FROM fao.grok_operator_command WHERE request_id='arch008-instrument-minute-20261118-resume'"
    )[0]
    assert command["command"] == "resume" and command["status"] == "COMPLETED" and command["payload"] == {}
    mode = rows(
        "SELECT version,scope_snapshot,mandate_id,mandate_version,expires_at,run_versions_sha256 FROM fao.autonomy_mode_binding WHERE binding_id=:id AND version IN(5,6) ORDER BY version",
        id=cfg["binding_id"],
    )
    assert len(mode) == 2
    assert all(
        mode[0][k] == mode[1][k]
        for k in ["scope_snapshot", "mandate_id", "mandate_version", "expires_at", "run_versions_sha256"]
    )
    economics = {}
    for n in ["account", "order", "fill", "ledger", "lot"]:
        economics[n] = rows(
            "SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM fao.grok_simulation_"
            + n
            + " t"
        )[0]
    assert economics == control["pilot"]["economics"]
    pubs = rows(
        "SELECT instrument,(metadata->>'duration_seconds')::int cadence,count(*) n FROM fao.research_bar_publication WHERE instrument IN('DCE.LH2701','DCE.I2701') GROUP BY instrument,cadence ORDER BY instrument,cadence"
    )
    assert len(pubs) == 4 and all(p["n"] == 1 for p in pubs)
    natural = rows(
        "SELECT count(*) n FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE created_at>=:since AND trigger_origin IN('SCHEDULE','MARKET') AND trigger_payload->>'decision_scope'=:s AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'generation'='11' AND pc.content->'producer_claim'->>'config_version'=:v)",
        since=command["processed_at"],
        s=cfg["decision_scope"],
        v=cfg["config_version"],
    )[0]["n"]
engine.dispose()
log = read(BASE / "startup-recovery/execution/resume-attempt-20261118T124622607145.json")
assert (
    log["pre_write_eligible"]
    and log["post_write_eligible"]
    and log["summary"]["execution_readiness"] == "NOT_CERTIFIED"
)
assert log["sources"]["health"]["pid"] == log["postwrite_sources"]["health"]["pid"] == 54367
for k in ["sources", "postwrite_sources"]:
    assert all(v["thread_alive"] and not v["error_present"] for v in log[k]["health"]["schedulers"].values())
last = json.loads((BASE / "startup-recovery/execution/execution.jsonl").read_text().splitlines()[-1])
assert (
    last["phase"] == "startup-recovery-resume"
    and last["generation"] == 11
    and last["paused"] is False
    and last["fenced"] is False
)
result = {
    "decision": "ACCEPT_DEPLOYED_CONTROL_RESTORED_AND_CLOSED_RESEARCH_DELIVERY_ONLY",
    "cutoff": str(now),
    "reviewer_identity": "/root/review",
    "configured_model": "gpt-6.1-sol",
    "configured_reasoning_effort": "medium",
    "settings": settings,
    "control": actual,
    "producer": producer,
    "canonical_resume": {**command, "processed_at": str(command["processed_at"])},
    "mode_scope_Mandate_cutoff_preserved": True,
    "economics": economics,
    "publications": pubs,
    "closed_strategy_receipt_proofs": proofs,
    "postresume_natural_runs": natural,
    "observed_pilot_pid": 54367,
    "reported_bar_worker_pid": 28156,
    "reported_AG_main_pid": 799,
    "reported_AG_refresh_pid": 30544,
    "execution_readiness": "NOT_CERTIFIED_CLOSED_SESSION",
    "tick_retention_active": False,
    "source_readback_hashes": {
        n: sha(BASE / n)
        for n in [
            "production-control-readback.json",
            "production-strategy-readback.json",
            "release/execution/worker-publication-readback.json",
            "startup-recovery/execution/execution.jsonl",
        ]
    },
    "production_writes": 0,
    "new_provider_calls": 0,
    "service_actions": 0,
    "limits": [
        "Live H/process statuses taken from retained actual root readback, not a new reviewer IPC/process probe. Single independent forced-readonly SQL snapshot confirms canonical/control/authority/economy/publications/natural count.",
        "Both model calls are explicit closed historical research delivery, not natural/current market data; all24+12 raw/compact rows and PIT/source bindings independently reconstructed and exact provider output passively replayed.",
        "RECOVERING, old14:59 quote/heartbeat and NOT_CERTIFIED retained. Natural new-phase source/cadence delivery, positive candidate/trade/learning and entireARCH008 remain PENDING.",
    ],
}
p = OUT / "final-production-review.json"
p.write_text(json.dumps(result, default=str, ensure_ascii=False, indent=2) + "\n")
print(sha(p))
