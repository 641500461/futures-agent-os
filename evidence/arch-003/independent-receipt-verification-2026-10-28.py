import json
import hashlib
from pathlib import Path
from datetime import UTC, datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, ExpertRegistry, invoke, MISSIONS
from futures_agent_os.agent_orchestration.arch_shadow import digest

base = Path("evidence/arch-003/2026-10-28")
registry = json.loads((base / "provider-qualification.json").read_text())
context = json.loads(Path("evidence/arch-003/frozen-research-context-2026-10-25.json").read_text())
roles = {}
for role in MISSIONS:
    e = registry["profiles"][role]
    p = ExpertProfile(**e["config"])
    q = e["qualification"]
    payload = p.payload()
    assert digest(payload) == q["profile_sha256"], role
    replay = invoke(p, q["input"], lambda r: q["provider_receipt"], profile_payload=payload)
    assert replay["status"] == "COMPLETED", (role, replay)
    assert replay["output"] == q["output"], role
    assert digest(q["input"]) == q["input_sha256"], role
    assert digest(payload) == digest(q["profile"]), role
    resolved, binding = ExpertRegistry(base / "provider-qualification.json").resolve(
        role, context["snapshot"], datetime.now(UTC)
    )
    roles[role] = {
        "revision": p.revision,
        "profile_sha256": q["profile_sha256"],
        "runner_version": payload["runner_version"],
        "runner_binary_sha256": payload["runner_binary_sha256"],
        "receipt_model": q["provider_receipt"]["model"],
        "receipt_effort": q["provider_receipt"]["reasoning_effort"],
        "receipt_response_id": q["provider_receipt"]["response_id"],
        "status": q["status"],
        "tokens": q["provider_receipt"]["usage"]["totalTokens"],
        "timeout_seconds": p.timeout_seconds,
    }
graph = json.loads((base / "provider-graph-probe.json").read_text())
result = graph["result"]
assert result["traces"], result
trace_check = {}
engine = create_engine("postgresql+psycopg://qiu@localhost/" + graph["database"])
with engine.connect() as con:
    rows = (
        con.execute(
            text("SELECT task_key,content,content_sha256 FROM agent_shadow.expert_trace WHERE run_id=:run"),
            {"run": graph["workflow_run_id"]},
        )
        .mappings()
        .all()
    )
    byrole = {row["task_key"]: row for row in rows}
    for role, t in result["traces"].items():
        assert t["status"] == "COMPLETED", (role, t)
        assert t["profile_sha256"] == roles[role]["profile_sha256"], role
        p = ExpertProfile(**t["profile"]["config"])
        replay = invoke(p, t["input"], lambda r: t["provider_receipt"], profile_payload=p.payload())
        assert replay["status"] == "COMPLETED" and replay["output"] == t["output"], role
        saved = byrole[role]
        clean = {k: v for k, v in t.items() if k != "checkpoint_reused"}
        assert digest(saved["content"]) == saved["content_sha256"] == digest(clean), role
        assert t["input"]["snapshot"] == context["snapshot"], role
        trace_check[role] = {
            "status": t["status"],
            "response_id": t["provider_receipt"]["response_id"],
            "new_call": not t["checkpoint_reused"],
            "tokens": t["provider_receipt"]["usage"]["totalTokens"],
            "db_exact_match": True,
            "timeout_seconds": t["budget"]["wall_seconds"],
        }
    orders = con.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one()
    fills = con.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one()
assert orders == fills == 0
assert result["execution_authority"] is False and result["side_effects"] == []
assert set(trace_check) >= {"main_select", "market_regime", "main_synthesize"}
assert any(e["task"]["task_key"] == "research" and e["status"] == "SKIPPED" for e in result["fan_in"]["executions"]), (
    result["fan_in"]
)
assert "failure_code" not in result, result
out = {
    "checked_at": datetime.now(UTC).isoformat(),
    "kind": "INDEPENDENT_STORED_REAL_RECEIPT_AND_DB_REVALIDATION_NO_PROVIDER_CALLS",
    "qualification_roles": roles,
    "graph_traces": trace_check,
    "graph_decision": result["decision"],
    "candidate_ready": result["candidate_ready"],
    "historical_source_at": context["snapshot"]["snapshot_at"],
    "database": graph["database"],
    "orders": orders,
    "fills": fills,
    "artifact_hashes": {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in [base / "provider-qualification.json", base / "provider-graph-probe.json"]
    },
}
Path("evidence/arch-003/independent-receipt-verification-2026-10-28.json").write_text(json.dumps(out, indent=2) + "\n")
print(json.dumps(out, indent=2))
