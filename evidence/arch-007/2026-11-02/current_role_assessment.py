"""Reproducible read-only assessment; frozen receipt replay uses no provider."""

import json
from pathlib import Path
from datetime import UTC, datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile
from futures_agent_os.agent_orchestration.arch_shadow import digest

B = Path("evidence/arch-007/2026-11-02")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
out = {
    "model": "gpt-6.1-sol",
    "reasoning_effort": "medium",
    "production_writes": False,
    "provider_calls": 0,
    "registries": {},
}
for kind, cls in [("expert", ExpertProfile), ("full_phase", FullPhaseProfile)]:
    p = Path(cfg[kind + "_registry"])
    x = json.loads(p.read_text())
    rows = {}
    for role, e in x["profiles"].items():
        current = cls(**e["config"]).payload()
        frozen = e["qualification"]["profile"]
        diff = {k: {"qualified": frozen.get(k), "current": v} for k, v in current.items() if frozen.get(k) != v}
        rows[role] = {
            "qualification_status": e["qualification"]["status"],
            "identity_diff": diff,
            "matches_current": e["qualification"]["profile_sha256"] == digest(current),
        }
    out["registries"][kind] = {
        "path": str(p),
        "activation": x["activation"],
        "activation_expired": datetime.fromisoformat(x["activation"]["active_until"]) < datetime.now(UTC),
        "roles": rows,
        "profiles_sha256": digest(x["profiles"]),
    }
eng = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with eng.connect() as c:
    out["read_only"] = c.execute(text("show transaction_read_only")).scalar_one()
    out["observed_at"] = str(c.execute(text("select clock_timestamp()")).scalar_one())
    out["latest_runs"] = []
    for r in c.execute(
        text(
            "select run_id,trigger_origin,run_status,created_at from agent_checkpoint.v3_autonomy_workflow_run order by created_at desc limit 4"
        )
    ).mappings():
        rr = dict(r)
        rid = str(r["run_id"])
        rr["traces"] = [
            {
                "task_key": t["task_key"],
                "status": t["content"].get("status"),
                "failure_code": t["content"].get("failure_code"),
            }
            for t in c.execute(
                text("select task_key,content from agent_shadow.expert_trace where run_id=:r"), {"r": rid}
            ).mappings()
        ]
        rr["artifacts"] = [
            {"kind": a["kind"], "content": a["content"]}
            for a in c.execute(
                text("select kind,content from agent_shadow.artifact where run_id=:r and kind='OPPORTUNITY_SCAN'"),
                {"r": rid},
            ).mappings()
        ]
        out["latest_runs"].append(rr)
raw = json.loads((B / "current-main-readonly-raw.json").read_text())
out["target_run_id"] = "775e07d1-80a7-5831-bb91-bfd65173c618"
out["target_traces"] = []
for t in raw["target_traces"]:
    ct = t["content"]
    out["target_traces"].append(
        {
            "role": t["task_key"],
            **{
                k: ct.get(k)
                for k in [
                    "status",
                    "failure_code",
                    "started_at",
                    "finished_at",
                    "deadline_exceeded",
                    "timeout_classification",
                ]
            },
            "provider_receipt": ct.get("provider_receipt") if t["task_key"] == "main_synthesize" else None,
        }
    )
out["conclusion"] = (
    "Current identity mismatch requires legitimate current-runner qualification or exact previous identity restoration before activation. Historical synth provider failure has no error details; do not infer rate/capacity cause. Activation-only candidate is NOT_READY."
)
(B / "current-role-assessment.json").write_text(json.dumps(out, default=str, indent=2) + "\n")
print(json.dumps({"registries": out["registries"], "latest_runs": out["latest_runs"]}, default=str, indent=2))
