"""Read-only deployment evidence. Never migrate, write, or drive service/Bot."""

import json
import hashlib
import plistlib
import subprocess
from datetime import datetime
from pathlib import Path
from sqlalchemy import create_engine, text

E = Path("evidence/arch-007/2026-10-30")
engine = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
queries = {
    "clock": "SELECT clock_timestamp() AS now",
    "migration": "SELECT version_num FROM public.alembic_version",
    "account": "SELECT account_id,initial_cash,cash,realized_pnl,fees,config_sha256 FROM fao.grok_simulation_account",
    "producer": "SELECT * FROM fao.arch_producer_binding",
    "strategies": "SELECT * FROM fao.arch_producer_strategy",
    "history": "SELECT * FROM fao.arch_producer_history ORDER BY generation",
    "control": "SELECT paused,stop_token,stop_ack_token FROM fao.grok_operator_control",
    "service": "SELECT *,clock_timestamp()-heartbeat_at AS heartbeat_age FROM fao.grok_simulation_service",
    "health": "SELECT * FROM fao.autonomy_health_permit",
    "work_status": "SELECT kind,status,count(*) AS count FROM fao.grok_operator_work GROUP BY kind,status ORDER BY kind,status",
    "legacy_transfer": "SELECT disposition,count(*) AS count FROM fao.arch_legacy_work_transfer GROUP BY disposition",
    "counts": "SELECT (SELECT count(*) FROM fao.grok_simulation_lot) AS lots,(SELECT count(*) FROM fao.grok_simulation_order) AS orders,(SELECT count(*) FROM fao.grok_simulation_fill) AS fills,(SELECT count(*) FROM fao.grok_simulation_ledger) AS ledger",
    "completed_records": "SELECT (SELECT count(*) FROM fao.grok_operator_review) AS grok_operator_review,(SELECT count(*) FROM fao.grok_learning_trade_review) AS grok_learning_trade_review,(SELECT count(*) FROM fao.grok_operator_daily_report) AS grok_operator_daily_report,(SELECT count(*) FROM fao.grok_operator_weekly_report) AS grok_operator_weekly_report",
    "shadow": "SELECT (SELECT count(*) FROM agent_shadow.artifact) AS artifacts,(SELECT count(*) FROM agent_checkpoint.v3_autonomy_workflow_run) AS workflows",
}
out = {"scope": "Independent production read-only paused deployment; no service/Bot operations", "facts": {}}
with engine.connect() as c:
    out["transaction_read_only"] = c.execute(text("SHOW transaction_read_only")).scalar_one()
    for name, query in queries.items():
        out["facts"][name] = [dict(row) for row in c.execute(text(query)).mappings()]
    pairs = (
        c.execute(
            text(
                "SELECT w.*, t.source_snapshot FROM fao.arch_legacy_work_transfer t JOIN fao.grok_operator_work w USING(work_id) WHERE t.disposition='PRESERVED_DELIVERY_PENDING'"
            )
        )
        .mappings()
        .all()
    )
    mismatches = []
    for row in pairs:
        for key, val in row["source_snapshot"].items():
            actual = row[key]
            if isinstance(actual, datetime) and val is not None:
                val = datetime.fromisoformat(val)
            elif key == "work_id":
                val, actual = str(val), str(actual)
            if actual != val:
                mismatches.append(
                    {"work_id": str(row["work_id"]), "field": key, "actual": str(actual), "original": str(val)}
                )
    out["preserved_work_comparison"] = {"records": len(pairs), "mismatches": mismatches}
    baseline = json.loads((E / "legacy-work-and-outage-inventory.json").read_text())
    private = json.loads(Path(baseline["pending_research_full_manifest"]["local_backup"]).read_text())
    ids = [str(x["work_id"]) for x in private["active_work"] if x["kind"] == "RESEARCH_CONTEXT"]
    expired = set(
        str(x)
        for x in c.execute(
            text("SELECT work_id FROM fao.grok_operator_work WHERE kind='RESEARCH_CONTEXT' AND status='EXPIRED'")
        ).scalars()
    )
    out["initial_pending_research_expired"] = {"initial_count": len(ids), "all_expired": set(ids) <= expired}
plist = Path("/Users/qiu/Library/LaunchAgents/com.qiu.futures-agent-os.simulation.plist")
p = plistlib.loads(plist.read_bytes())
args = p["ProgramArguments"]
out["launchd_plist"] = {
    "label": p["Label"],
    "internal_config": args[args.index("--internal-config") + 1] if "--internal-config" in args else None,
    "script": next((a for a in args if a.endswith("run_grok_simulation_service.py")), None),
    "sha256": hashlib.sha256(plist.read_bytes()).hexdigest(),
}
result = subprocess.run(["pgrep", "-f", "scripts/run_grok_simulation_service.py"], capture_output=True, text=True)
out["matching_pids"] = result.stdout.splitlines()
account = out["facts"]["account"][0]
old = json.loads((E / "existing-account-economic-scope.json").read_text())
out["economic_baseline_exact_match"] = all(
    str(account[k]) == str(old[k]) for k in ["account_id", "cash", "realized_pnl", "fees", "config_sha256"]
)
out["completed_records_baseline_match"] = (
    out["facts"]["completed_records"][0] == json.loads((E / "initial-production-inventory.json").read_text())["counts"]
)
Path("evidence/arch-007/review/paused-production-readonly.json").write_text(
    json.dumps(out, indent=2, default=str) + "\n"
)
print(json.dumps({k: v for k, v in out.items() if k != "facts"}, default=str))
print(
    json.dumps(
        {
            k: out["facts"][k]
            for k in ["clock", "producer", "control", "service", "counts", "legacy_transfer", "health", "shadow"]
        },
        default=str,
    )
)
