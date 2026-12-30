"""One SELECT-only ARCH-008 checkpoint; no providers or business operations.

Run from repository root: .venv/bin/python evidence/arch-008/2026-11-09/read_current.py
Writes only a private local evidence file; never prints database credentials.
"""

import importlib.util
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.grok_pull import GrokBinding


ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "observer", ROOT / "evidence/arch-008/2026-11-06/night-observer-v5/observer.py"
)
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)
cfg = json.loads((ROOT / ".runtime/arch007-installed-runtime.json").read_text())
urls = [
    line.split("=", 1)[1].strip()
    for line in (ROOT / ".runtime/arch008-research-inputs/refresh-db.env").read_text().splitlines()
    if line.startswith("FAO_DATABASE_URL=")
]
assert len(urls) == 1 and urls[0]
params = {
    "account_id": cfg["account_id"],
    "account_uuid": cfg["account_id"].removeprefix("simulation_account_"),
    "scope": cfg["decision_scope"],
    "instrument": cfg["instrument"],
    "config": cfg["config_version"],
    "generation": "20",
    "since": "2026-11-07T00:20:19.652575+08:00",
}
params["channel_binding"] = GrokBinding(
    cfg["account_id"], cfg["decision_scope"], (cfg["strategy_ref"],), "futures-agent-os"
).key
queries = {
    key: observer.QUERIES[key]
    for key in (
        "service",
        "producer",
        "producer_count",
        "control",
        "quote",
        "economics",
        "lots",
        "orders",
        "open_outages",
        "runs",
        "owner",
        "fills",
        "learning",
        "freezes",
        "results",
        "refresh_jobs",
        "proposal_catalog",
        "research_results",
    )
}
queries["run_totals"] = (
    "select w.run_status,count(*) count,min(w.created_at) first_at,max(w.created_at) last_at "
    "from agent_checkpoint.v3_autonomy_workflow_run w " + observer.PIN + " group by 1"
)
queries["provider_status_totals"] = (
    "select t.task_key,t.content->>'status' status,t.content->>'failure_code' failure_code,count(*) count "
    "from agent_shadow.expert_trace t join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) "
    + observer.PIN
    + " and t.content->>'implementation_kind'='LLM_PROVIDER' group by 1,2,3"
)
queries["recent_decisions"] = (
    "select t.run_id,t.task_key,t.recorded_at,t.content->>'status' status,"
    "t.content->>'failure_code' failure_code,t.content->'output' output,"
    "t.content->'provider_receipt'->'usage' usage,t.content->'token_budget_warnings' warnings "
    "from agent_shadow.expert_trace t join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) "
    + observer.PIN
    + " and t.content->>'implementation_kind'='LLM_PROVIDER' "
    "order by t.recorded_at desc limit 18"
)
queries["artifact_diagnostics"] = (
    "select a.run_id,a.kind,a.recorded_at,a.content->>'decision' decision,"
    "a.content->>'failure_code' failure_code,a.content->>'summary' summary,"
    "a.content->'research_result'->>'failure_code' research_failure,"
    "a.content->'research_result'->>'summary' research_summary,"
    "a.content->'research_result'->'research_proposal_gaps' research_gaps "
    "from agent_shadow.artifact a join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) "
    + observer.PIN
    + " order by a.recorded_at desc limit 18"
)
queries["channel_totals"] = (
    "select o.delivery_state,coalesce(r.delivery_level,'NO_RECEIPT') receipt_level,count(*) count "
    "from fao.outbox o left join fao.grok_channel_receipt r using(outbox_id) "
    "where o.channel='grok' and o.conversation_id='futures-agent-os' "
    "and o.payload->'payload'->>'binding_key'=:channel_binding group by 1,2"
)
queries["order_states"] = (
    "select status,count(*) count from fao.grok_simulation_order where account_id=:account_uuid group by status"
)
engine = create_engine(urls[0], connect_args={"options": observer.historic.READ_ONLY_OPTIONS}, hide_parameters=True)
try:
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        assert conn.execute(text("show transaction_read_only")).scalar_one() == "on"
        assert conn.execute(text("show transaction_isolation")).scalar_one() == "repeatable read"
        result = {
            "observed_at": str(conn.execute(text("select transaction_timestamp()")).scalar_one()),
            "read_only": True,
            "isolation": "repeatable read",
            "scope": "g20 exact installed config since actual resume; recent lists truncated; aggregates full scope",
        }
        for key, sql in queries.items():
            result[key] = [dict(row) for row in conn.execute(text(sql), params).mappings()]
        conn.rollback()
    result["jobs"] = observer.services()
    destination = ROOT / ".runtime/arch008-private/2026-11-09/current-readback-v2.json"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(result, indent=2, default=str) + "\n")
    destination.chmod(0o600)
    print(json.dumps({"observed_at": result["observed_at"], "private_output": str(destination)}))
except Exception as exc:
    print(json.dumps({"status": "READBACK_FAILED", "error_type": type(exc).__name__}))
    raise SystemExit(1) from None
finally:
    engine.dispose()
