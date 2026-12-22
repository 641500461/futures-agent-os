"""Readonly stage evidence before activation continuity fix; no new model calls."""

import json
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke

R = Path("evidence/arch-007/review")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
reg = json.loads(Path(cfg["expert_registry"]).read_text())
runs = [
    "002309a6-4278-5d4d-b234-ccd082d60012",
    "a445f809-82b9-5c52-9098-4bd526552b30",
    "52171cee-45f3-5740-bf64-f7c4a6786187",
]
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
o = {
    "task": "ARCH-007",
    "scope": "Historical g9 unpaused stage before24h activation continuity fix; cannot replace subsequent changed-source deployment proof",
    "production_writes": False,
    "new_provider_calls": False,
    "task_complete": False,
    "activation_continuity_gap_still_blocking": True,
    "runs": [],
}
with E.connect() as c:
    o["observed_at"] = str(c.execute(text("select clock_timestamp()")).scalar_one())
    for run in runs:
        w = dict(
            c.execute(
                text(
                    "select run_id,trigger_origin,run_status,created_at from agent_checkpoint.v3_autonomy_workflow_run where run_id=:id"
                ),
                {"id": run},
            )
            .mappings()
            .one()
        )
        s = c.execute(
            text("select content from agent_shadow.artifact where run_id=:id and kind='SNAPSHOT'"), {"id": run}
        ).scalar_one()
        traces = [
            dict(r)
            for r in c.execute(
                text("select task_key,content from agent_shadow.expert_trace where run_id=:id"), {"id": run}
            ).mappings()
        ]
        pin = next(t["content"] for t in traces if t["task_key"] == "arch007:producer-claim")
        proof = {
            "workflow": w,
            "producer_pin": pin,
            "snapshot_risk_facts": s.get("risk_facts"),
            "execution_authority": s.get("execution_authority"),
            "actual_provider_traces": {},
        }
        for row in traces:
            t = row["content"]
            if t.get("implementation_kind") != "LLM_PROVIDER":
                continue
            p = ExpertProfile(**t["profile"]["config"])
            identity = reg["profiles"][p.role]["qualification"]["profile"]
            receipt = t["provider_receipt"]
            replay = invoke(p, t["input"], lambda request, receipt=receipt: receipt, profile_payload=identity)
            proof["actual_provider_traces"][p.role] = {
                "status": t["status"],
                "provider_status": receipt["status"],
                "stored_exact_qualified_identity": identity == t["profile"],
                "input_digest_valid": digest(t["input"]) == t["input_sha256"],
                "same_riskfacts": t["input"].get("snapshot", {}).get("risk_facts") == s.get("risk_facts"),
                "frozen_receipt_replay": replay["status"],
                "response_id": receipt["response_id"],
                "model": receipt["model"],
                "effort": receipt["reasoning_effort"],
                "output": t["output"],
            }
        o["runs"].append(proof)
(R / "2026-11-02-g9-unpaused-stage-trace-readonly.json").write_text(json.dumps(o, indent=2, default=str) + "\n")
for r in o["runs"]:
    print(
        str(r["workflow"]["run_id"]),
        r["workflow"]["trigger_origin"],
        r["workflow"]["run_status"],
        {k: v["output"].get("summary") for k, v in r["actual_provider_traces"].items()},
    )
