"""One-shot bounded ARCH008 readback. No provider invocation or runtime writes."""

import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff

BASE = Path("evidence/arch-008/2026-11-03")
PRIVATE = Path(".runtime/arch008-private/2026-11-03")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
cal = json.loads(Path(cfg["calendar_file"]).read_text())
out = {
    "task": "ARCH-008",
    "record_type": "PARTIAL_OBSERVATION_PREFLIGHT",
    "implementation": {
        "model": "GPT-6.1 Sol",
        "reasoning_effort": "medium",
        "provider_model_metadata": "NOT_EXPOSED",
        "identity": "/root/arch008_start",
    },
    "production_writes": False,
    "provider_calls": False,
    "external_messages": False,
    "command": ".venv/bin/python evidence/arch-008/2026-11-03/preflight.py",
}
e = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
queries = {
    "producer": "select account_id,decision_scope,producer_id,generation,state,config_version from fao.arch_producer_binding",
    "control": "select paused,stop_token is not null as stop_fence_present from fao.grok_operator_control",
    "service": "select status,started_at,heartbeat_at,last_quote_at from fao.grok_simulation_service",
    "quote": "select m.snapshot_id,m.instrument,m.trading_date,m.as_of,m.bid_price,m.ask_price,e.status,e.source_ref,e.event_time,e.available_time,e.processed_at from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument=:i and e.status='CONSUMED' order by m.consume_seq desc limit 1",
    "context": "select payload from fao.grok_operator_context_by_instrument where instrument=:i",
    "economics": "select account_id,cash,realized_pnl,fees,daily_trading_date from fao.grok_simulation_account where account_id=:a",
    "mandate": "select mandate_id,version,status,expires_at from fao.simulation_autonomy_mandate where mandate_id=:m order by version desc limit 1",
    "mode": "select binding_id,version,binding_status,expires_at from fao.autonomy_mode_binding where binding_id=:b order by version desc limit 1",
    "open_outages": "select started_at,ended_at from fao.grok_simulation_outage where ended_at is null",
    "learning_episode": "select episode_key,instrument,reviewed_at from fao.arch_learning_episode where account_id=:a and instrument=:i order by reviewed_at desc limit 10",
    "learning_result": "select r.episode_key,r.result_ref,r.recorded_at from fao.arch_learning_result r join fao.arch_learning_episode e using(episode_key) where e.account_id=:a and e.instrument=:i order by r.recorded_at desc limit 10",
}
with e.connect() as c:
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    now = c.execute(text("select transaction_timestamp()")).scalar_one()
    out["observed_at"] = now
    out["transaction_read_only"] = c.execute(text("show transaction_read_only")).scalar_one()
    out["transaction_isolation"] = c.execute(text("show transaction_isolation")).scalar_one()
    out["queries"] = queries
    params = dict(
        i=cfg["instrument"],
        a=cfg["account_id"].removeprefix("simulation_account_"),
        m=cfg["mandate_id"],
        b=cfg["binding_id"],
    )
    for k, q in queries.items():
        out[k] = [dict(r) for r in c.execute(text(q), params).mappings()]
    out["counts"] = {
        t: c.execute(text("select count(*) from fao.grok_simulation_" + t), params).scalar_one()
        for t in ["lot", "order", "fill", "ledger"]
    }
    out["authority_cutoff"] = authority_cutoff(
        c, cfg, out["mandate"][0]["expires_at"], now, cfg["qualified_run_versions"][0]
    )
    out["roles"] = {}
    for name, cls in [("expert_registry", ExpertRegistry), ("full_phase_registry", FullPhaseRegistry)]:
        reg = json.loads(Path(cfg[name]).read_text())
        for role in reg["profiles"]:
            try:
                if name == "expert_registry":
                    cls(Path(cfg[name])).resolve(
                        role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, now
                    )
                else:
                    cls(Path(cfg[name])).resolve(
                        role,
                        account_id=cfg["account_id"],
                        decision_scope=cfg["decision_scope"],
                        strategy_ref=cfg["strategy_ref"],
                        now=now,
                    )
                out["roles"][name + ":" + role] = "CURRENT_RESOLVE_PASS"
            except Exception as exc:
                out["roles"][name + ":" + role] = str(exc)
    c.rollback()
out["calendar"] = {
    "path": cfg["calendar_file"],
    "exact_pin_match": hashlib.sha256(Path(cfg["calendar_file"]).read_bytes()).hexdigest() == cfg["calendar_sha256"],
    "sha256": cfg["calendar_sha256"],
    "release_version": cal["release_version"],
    "schedules": [
        s for s in cal["schedules"] if s["variety"] == "SHFE.AG" and s["trading_date"] in ["2026-11-03", "2026-11-04"]
    ],
    "closures": cal["closures"],
    "selection_cutoff": now,
}
out["scope"] = {
    k: cfg[k]
    for k in ["account_id", "decision_scope", "strategy_ref", "instrument", "config_version", "real_routing_enabled"]
}
out["learning_bindings"] = json.loads(Path(".runtime/arch007-learning-bindings.json").read_text())
out["workers"] = {}
for label in ["com.qiu.futures-agent-os.simulation", "sg.fao.arch007.learning", "sg.fao.arch007.delivery"]:
    r = subprocess.run(
        ["launchctl", "print", f"gui/{__import__('os').getuid()}/{label}"], capture_output=True, text=True
    )
    out["workers"][label] = {
        "exit_code": r.returncode,
        "state_lines": [s.strip() for s in r.stdout.splitlines() if s.strip().startswith(("state =", "pid ="))],
    }
service = out["service"][0]
q = out["quote"][0]
context = out["context"][0]["payload"]
out["freshness"] = {
    "heartbeat_age_seconds": (now - service["heartbeat_at"]).total_seconds(),
    "quote_age_seconds": (now - q["as_of"]).total_seconds(),
    "exact_context_snapshot_match": context["snapshot_id"].endswith(str(q["snapshot_id"])),
    "stored_quality": context["quality"],
    "context_expires_at": context["expires_at"],
    "execution_quote_fresh": now <= datetime.fromisoformat(context["expires_at"]),
    "phase": "BREAK 11:30-13:30 CST per exact pin; old Q4 during break is not fresh execution evidence",
}
out["limitations"] = [
    "Partial point-in-time preflight only; complete day NOT_STARTED",
    "Nov3 first phase Nov2 21:00 missed; no retrospective coverage",
    "Nov4 runtime continuous starts Nov3 21:00; external official observation envelope starts20:55 and includes day08:55 auction; acquired corroboration must remain distinct from original weekday provenance",
    "No collector installed or running by this task",
    "Learning registry empty; real trade OHLCV/volume/OI not supplied by bid/ask Q4; actual strategy-specific availability unresolved",
]
PRIVATE.mkdir(parents=True, exist_ok=True)
(PRIVATE / "preflight-raw.json").write_text(json.dumps(out, indent=2, default=str) + "\n")


def redact(v):
    if isinstance(v, dict):
        return {k: redact(x) for k, x in v.items()}
    if isinstance(v, list):
        return [redact(x) for x in v]
    if isinstance(v, str):
        return re.sub(r"[0-9a-f]{64}", lambda m: m.group()[:12] + "…", v)
    return v


(BASE / "preflight.json").write_text(json.dumps(redact(out), indent=2, default=str) + "\n")
print(
    json.dumps(
        redact(
            {
                "observed_at": now,
                "freshness": out["freshness"],
                "roles": out["roles"],
                "counts": out["counts"],
                "workers": out["workers"],
            }
        ),
        indent=2,
        default=str,
    )
)
