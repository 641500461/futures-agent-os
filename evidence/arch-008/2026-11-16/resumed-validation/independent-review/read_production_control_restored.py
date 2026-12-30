"""One bounded read-only RR production verification and fixed H IPC read. Never reads S."""

from pathlib import Path
from datetime import datetime
from uuid import UUID
import hashlib
import json
import subprocess
from sqlalchemy import create_engine, text
from futures_agent_os.adapters.grok_service_control import LaunchdServiceControl
from futures_agent_os.adapters.pilot_current_q4 import fetch_pair
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile
from futures_agent_os.agent_orchestration.arch_shadow import digest

B = Path("evidence/arch-008/2026-11-16/resumed-validation")
D = B / "strategy-phase/resume-current-sources"
R = B / "independent-review"


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def read(p):
    return json.loads(p.read_text())


m = read(D / "manifest.json")
cfg = read(Path(".runtime/maint004/installed.json"))
files = {}
for name, row in m["files"].items():
    assert sha(Path(name)) == row["after"]
    files[name] = row["after"]
for name, h in m["unchanged"].items():
    assert sha(Path(name)) == h
    files[name] = h
experts = read(Path(".runtime/maint004/experts.json"))
full = read(Path(".runtime/maint004/full.json"))
before = read(B / "strategy-phase-repair/pre-qualification-experts.json")
beforefull = read(B / "strategy-phase-repair/pre-qualification-full.json")
receipt = read(B / "strategy-phase-repair/real-strategy7-qualification.json")
assert len(experts["profiles"]) + len(full["profiles"]) == 14
assert (
    all(v == before["profiles"][k] for k, v in experts["profiles"].items() if k != "strategy")
    and full["profiles"] == beforefull["profiles"]
)
s = experts["profiles"]["strategy"]
assert s["qualification"] == receipt
assert (
    digest(ExpertProfile(**s["config"]).payload())
    == receipt["profile_sha256"]
    == "bf40e89beefbbcb08350363e6aeb8ae26a71f1014167695a4db2bf6919bd4dfd"
)
launch = LaunchdServiceControl(label=m["label"], plist=Path(m["plist"]))
status = launch.status()
assert status["running"] and status["pid"] == 70912
proc = subprocess.run(
    ["ps", "-p", "70912", "-o", "command="], capture_output=True, text=True, check=True
).stdout.strip()
assert (
    "/Users/qiu/work/futures-agent-os/scripts/run_live_event_pilot.py" in proc
    and "--main-config /Users/qiu/work/futures-agent-os/.runtime/maint004/installed.json" in proc
)
engine = create_engine(m["db_url"], hide_parameters=True)
with engine.connect() as c:
    with c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        c.execute(text("SET LOCAL statement_timeout='10s'"))
        c.execute(text("SET LOCAL lock_timeout='3s'"))
        meta = dict(
            c.execute(
                text(
                    "SELECT current_database() database,clock_timestamp() at,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
                )
            )
            .mappings()
            .one()
        )
        assert (
            meta["database"] == "fao_maint003_pilot"
            and meta["read_only"] == "on"
            and meta["isolation"] == "repeatable read"
        )

        def rows(sql, params=None):
            return [dict(x) for x in c.execute(text(sql), params or {}).mappings()]

        ctl = rows(
            "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
        )[0]
        assert ctl == {"paused": False, "fenced": False, "request_id": m["resume_request"]}
        commands = rows(
            "SELECT request_id,command,status,submitted_at,processed_at FROM fao.grok_operator_command WHERE request_id=:r",
            {"r": m["resume_request"]},
        )
        assert len(commands) == 1 and commands[0]["status"] == "COMPLETED" and commands[0]["command"] == "resume"
        resumed = commands[0]["processed_at"]
        assert resumed.isoformat() == "2026-11-16T15:31:08.787008+08:00"
        producer = rows(
            "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id=:id AND decision_scope=:s",
            {"id": UUID(m["account_id"]), "s": m["scope"]},
        )[0]
        assert producer == {
            "producer_id": "internal-main",
            "generation": 7,
            "state": "ACTIVE",
            "config_version": m["config_version"],
        }
        modes = rows(
            "SELECT version,run_versions_sha256,scope_snapshot,scope_sha256,expires_at FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version",
            {"id": UUID(cfg["binding_id"])},
        )
        assert modes[-1]["version"] == 4 and modes[-1]["run_versions_sha256"] == m["bundle"]
        mandate = rows(
            "SELECT mandate_id,version,status,simulation_account_id,scope,scope_sha256,risk_policy_ref,expires_at,authority_sha256 FROM fao.simulation_autonomy_mandate WHERE mandate_id=:id ORDER BY version",
            {"id": UUID(cfg["mandate_id"])},
        )
        old = read(R / "strategy7-authority-stage-readback.json")["original_mandate_preserved"]
        assert json.loads(json.dumps(mandate, default=str)) == old
        assert (
            modes[-1]["scope_snapshot"] == mandate[0]["scope"] and modes[-1]["expires_at"] == mandate[0]["expires_at"]
        )
        authority = authority_cutoff(c, cfg, datetime.fromisoformat(m["active_until"]), meta["at"], m["bundle"])
        economics = {}
        for n in ["account", "order", "fill", "ledger", "lot"]:
            economics[n] = rows(
                f"SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM fao.grok_simulation_{n} t"
            )[0]
        assert economics == m["economics"]
        working = rows(
            "SELECT count(*) n FROM fao.grok_simulation_order WHERE status IN ('ACCEPTED','WORKING','PARTIALLY_FILLED')"
        )[0]["n"]
        assert working == 0
        service = rows(
            "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
        )[0]
        assert service["status"] == "RECOVERING" and service["last_quote_at"] < resumed
        outages = rows("SELECT started_at,reason FROM fao.grok_simulation_outage WHERE ended_at IS NULL")
        assert all(x["reason"] == "SERVICE_RESTART_GAP" for x in outages)
        ordinary = rows(
            "SELECT trigger_payload->>'instrument' instrument,count(*) n FROM agent_checkpoint.v3_autonomy_workflow_run WHERE trigger_origin IN ('SCHEDULE','MARKET') AND created_at>=:at GROUP BY trigger_payload->>'instrument'",
            {"at": resumed},
        )
        assert not ordinary
engine.dispose()
health = fetch_pair(Path(".runtime/maint004"), 70912, health_only=True)
assert (
    health["kind"] == "MAINTENANCE_MAIN_STATUS"
    and health["pid"] == 70912
    and health["config_version"] == m["config_version"]
    and health["account_id"] == cfg["account_id"]
    and health["scope"] == m["scope"]
)
assert set(health["schedulers"]) == set(cfg["instruments"]) and all(
    x == {"thread_alive": True, "error_present": False} for x in health["schedulers"].values()
)
assert "sources" not in health and "cutoff" not in health
report = {
    "status": "INDEPENDENT_RR_PRODUCTION_CONTROL_RESTORED_READBACK",
    "meta": meta,
    "launchd": status,
    "process_command": proc,
    "control": ctl,
    "canonical_resume_command": commands,
    "producer": producer,
    "modes": modes,
    "original_mandate": mandate,
    "typed_authority_cutoff": authority,
    "economics": economics,
    "working_orders": working,
    "service": service,
    "outages": outages,
    "ordinary_runs_created_after_resume": ordinary,
    "health_only_H_reply": health,
    "installed_hashes": files,
    "profile14_preserved": True,
    "other13_exact_original": True,
    "strategy7_real_qualification_exact": True,
    "execution_readiness": "NOT_CERTIFIED",
    "certified_instruments": [],
    "production_mutations": 0,
    "real_model_calls": 0,
    "market_S_requests": 0,
    "health_H_requests": 1,
}
(R / "production-control-restored-readback.json").write_text(
    json.dumps(report, default=str, ensure_ascii=False, indent=2) + "\n"
)
print(report["status"])
