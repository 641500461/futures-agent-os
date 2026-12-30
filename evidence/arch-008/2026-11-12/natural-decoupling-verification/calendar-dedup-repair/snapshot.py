"""Coherent read-only installation/economic proof; no model or mutation port."""

from datetime import datetime, UTC
from pathlib import Path
import json
import argparse
import hashlib
import subprocess
import re
import os
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions

BASE = Path(__file__).resolve().parent
ROOT = BASE.parents[4]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("stage")
    a = p.parse_args()
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    engine = create_engine(
        "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp",
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=10000"},
    )
    with engine.connect() as c:
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))

        def rows(q, **v):
            return [dict(x) for x in c.execute(text(q), v).mappings()]

        r = {
            "stage": a.stage,
            "at": datetime.now(UTC).isoformat(),
            "transaction": rows(
                "SELECT current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
            ),
        }
        r["service"] = rows(
            "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
        )
        r["control"] = rows(
            "SELECT paused,stop_token IS NOT NULL fenced,updated_at,request_id FROM fao.grok_operator_control WHERE singleton"
        )
        r["producer"] = rows(
            "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE decision_scope='main-lh-i-simulation'"
        )
        r["lots"] = rows("SELECT lot_id,instrument,quantity,stop_price FROM fao.grok_simulation_lot")
        r["working"] = rows(
            "SELECT order_id,instrument,status FROM fao.grok_simulation_order WHERE status NOT IN ('FILLED','CANCELLED','REJECTED')"
        )
        r["commands"] = rows(
            "SELECT request_id,status,processed_at FROM fao.grok_operator_command WHERE request_id LIKE 'arch008-calendar-dedup-%' ORDER BY processed_at,request_id"
        )
        r["economic_fingerprints"] = {
            t: rows(
                f"SELECT count(*) n,md5(COALESCE(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) hash FROM {t} t"
            )[0]
            for t in [
                "fao.grok_simulation_account",
                "fao.grok_simulation_order",
                "fao.grok_simulation_fill",
                "fao.grok_simulation_ledger",
                "fao.grok_simulation_lot",
            ]
        }
        c.rollback()
    raw = subprocess.run(
        ["launchctl", "print", f"gui/{os.getuid()}/com.qiu.futures-agent-os.event-quote-pilot"],
        capture_output=True,
        text=True,
    )
    m = re.search(r"^\s*pid = (\d+)\s*$", raw.stdout, re.M)
    r["pid"] = int(m[1]) if m else None
    r["config_version"] = cfg["config_version"]
    r["binding_version"] = cfg["binding_version"]
    r["bundle"] = runtime_versions(
        *(Path(cfg[k]) for k in ["expert_registry", "full_phase_registry", "execution_policy"])
    )
    r["file_hashes"] = {
        str(x): hashlib.sha256((ROOT / x).read_bytes()).hexdigest()
        for x in [
            Path("src/futures_agent_os/agent_orchestration/v3_parallel.py"),
            Path("src/futures_agent_os/adapters/tqsdk_session_status.py"),
            Path("src/futures_agent_os/adapters/pilot_startup_registry.py"),
            Path("scripts/run_live_event_pilot.py"),
            Path(".runtime/maint004/installed.json"),
            Path(".runtime/maint004/experts.json"),
            Path(".runtime/maint004/full.json"),
            Path(".runtime/maint004/execution-policy.json"),
        ]
    }
    (BASE / (a.stage + ".json")).write_text(json.dumps(r, ensure_ascii=False, indent=2, default=str) + "\n")
    print(
        json.dumps(
            {k: r[k] for k in ["at", "pid", "service", "control", "producer", "lots", "working", "commands", "bundle"]},
            ensure_ascii=False,
            default=str,
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
