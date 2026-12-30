"""Read and passively revalidate ordinary postresume synthesis; never dispatch a model."""

from pathlib import Path
from datetime import datetime, UTC
import json
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest

root = Path.cwd()
base = root / "evidence/arch-008/2026-11-18/synth50"
here = base / "independent-review"


def read(p):
    return json.loads(Path(p).read_text())


cfg = read(root / ".runtime/maint004/installed.json")
entry = read(cfg["expert_registry"])["profiles"]["main_synthesize"]
profile = ExpertProfile(**entry["config"])
identity = profile.payload()
assert profile.max_tokens == 50000 and digest(identity) == entry["qualification"]["profile_sha256"]
e = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", hide_parameters=True)
with e.connect() as c, c.begin():
    c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    c.execute(text("SET LOCAL statement_timeout='10s'"))

    def rows(sql, **p):
        return [dict(r) for r in c.execute(text(sql), p).mappings()]

    settings = rows(
        "SELECT current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation"
    )[0]
    assert settings == {"read_only": "on", "isolation": "repeatable read"}
    cutoff = rows("SELECT clock_timestamp() now")[0]["now"]
    resume = rows(
        "SELECT status,processed_at FROM fao.grok_operator_command WHERE request_id='arch008-synth50-20261118-resume'"
    )[0]
    assert resume["status"] == "COMPLETED"
    control = rows(
        "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
    )[0]
    assert control == {"paused": False, "fenced": False, "request_id": "arch008-synth50-20261118-resume"}
    traces = rows(
        """SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'instrument' instrument,t.recorded_at,t.content_sha256,t.content FROM agent_checkpoint.v3_autonomy_workflow_run r JOIN agent_shadow.expert_trace t USING(run_id) WHERE r.created_at>=:since AND r.trigger_origin IN('SCHEDULE','MARKET') AND r.trigger_payload->>'decision_scope'=:s AND r.trigger_payload->>'account_id' IN(:a,:typed) AND t.task_key='main_synthesize' AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'config_version'=:config AND pc.content->'producer_claim'->>'generation'='9' AND pc.content->'producer_claim'->>'producer_id'='internal-main') ORDER BY t.recorded_at""",
        since=resume["processed_at"],
        s=cfg["decision_scope"],
        a=cfg["account_id"].removeprefix("simulation_account_"),
        typed=cfg["account_id"],
        config=cfg["config_version"],
    )
    proofs = []
    for row in traces:
        t = row["content"]
        assert t["profile_sha256"] == digest(identity) and t["profile"] == identity and t["budget"]["tokens"] == 50000
        assert digest(t["input"]) == t["input_sha256"]
        replay = invoke(profile, t["input"], lambda _: t["provider_receipt"], profile_payload=identity)
        assert replay["status"] == "COMPLETED" and replay["output"] == t["output"] and t["status"] == "COMPLETED"
        assert datetime.fromisoformat(t["finished_at"]) <= datetime.fromisoformat(t["deadline"])
        proofs.append(
            {
                "run_id": str(row["run_id"]),
                "created_at": str(row["created_at"]),
                "instrument": row["instrument"],
                "trigger_origin": row["trigger_origin"],
                "recorded_at": str(row["recorded_at"]),
                "trace_sha256": row["content_sha256"],
                "status": t["status"],
                "passive_replay_status": replay["status"],
                "profile_sha256": t["profile_sha256"],
                "input_sha256": t["input_sha256"],
                "budget": t["budget"],
                "usage": t["provider_receipt"]["usage"],
                "decision": t["output"]["decision"],
                "summary": t["output"]["summary"],
                "warnings": t.get("token_budget_warnings", []),
            }
        )
    econ = {}
    for n in ["account", "order", "fill", "ledger", "lot"]:
        econ[n] = rows(
            "SELECT count(*) n,md5(coalesce(string_agg(row_to_json(t)::text,E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM fao.grok_simulation_"
            + n
            + " t"
        )[0]
    assert econ == read(base / "before-economics.json")["economics"]
    result = {
        "cutoff": str(cutoff),
        "settings": settings,
        "control": control,
        "resumed_at": str(resume["processed_at"]),
        "proofs": proofs,
        "paired_instruments": sorted({p["instrument"] for p in proofs}),
        "economics_exact_baseline": True,
        "economics": econ,
        "new_provider_calls": 0,
        "production_writes": 0,
    }
e.dispose()
path = here / ("natural-snapshot-" + datetime.now(UTC).strftime("%H%M%S%f") + ".json")
path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
print(path)
