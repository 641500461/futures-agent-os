"""Read the installed cap and natural SCHEDULE/MARKET results from the pilot."""

import argparse
from datetime import datetime
import json
from pathlib import Path

from sqlalchemy import create_engine, text

from futures_agent_os.agent_orchestration.arch_shadow import digest


def read(path: Path):
    return json.loads(path.read_text())


def verify(since: str):
    config = read(Path(".runtime/maint004/installed.json"))
    expert = read(Path(config["expert_registry"]))
    full = read(Path(config["full_phase_registry"]))
    roles = {
        f"{kind}.{key}": value["config"]["max_tokens"]
        for kind, registry in (("research", expert), ("full_plan", full))
        for key, value in registry["profiles"].items()
    }
    assert len(roles) == 14 and roles["research.main_synthesize"] == 50_000
    assert set(value for key, value in roles.items() if key != "research.main_synthesize") == {32_000}
    profile_sha = expert["profiles"]["main_synthesize"]["qualification"]["profile_sha256"]
    assert digest(expert["profiles"]["main_synthesize"]["qualification"]["profile"]) == profile_sha
    engine = create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", hide_parameters=True)
    params = {
        "typed": config["account_id"],
        "account": config["account_id"].removeprefix("simulation_account_"),
        "scope": config["decision_scope"],
        "config": config["config_version"],
        "since": since,
    }
    try:
        with engine.connect() as conn, conn.begin():
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout='10s'"))

            def rows(query):
                return [dict(row) for row in conn.execute(text(query), params).mappings()]

            control = rows(
                "SELECT transaction_timestamp() cutoff,paused,stop_token IS NOT NULL fenced,request_id "
                "FROM fao.grok_operator_control WHERE singleton"
            )[0]
            producer = rows(
                "SELECT generation,state,producer_id,config_version FROM fao.arch_producer_binding "
                "WHERE account_id::text=:account AND decision_scope=:scope"
            )[0]
            assert producer["config_version"] == params["config"] and producer["producer_id"] == "internal-main"
            params["generation"] = str(producer["generation"])
            calls = rows("""
                SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'instrument' instrument,
                       t.recorded_at,t.content_sha256,t.content->>'profile_sha256' profile_sha256,
                       t.content->>'status' status,t.content->>'failure_code' failure_code,
                       t.content->'budget'->'tokens' cap,t.content->'provider_receipt'->'usage'->'totalTokens' total_tokens,
                       t.content->'output'->>'decision' decision
                FROM agent_checkpoint.v3_autonomy_workflow_run r JOIN agent_shadow.expert_trace t USING(run_id)
                WHERE r.created_at>=CAST(:since AS timestamptz) AND r.trigger_origin IN ('SCHEDULE','MARKET')
                  AND r.trigger_payload->>'account_id' IN (:typed,:account) AND r.trigger_payload->>'decision_scope'=:scope
                  AND upper(r.trigger_payload->>'instrument') IN ('DCE.LH2701','DCE.I2701')
                  AND t.task_key='main_synthesize' AND t.content->>'implementation_kind'='LLM_PROVIDER'
                  AND EXISTS (SELECT 1 FROM agent_shadow.expert_trace claim WHERE claim.run_id=r.run_id
                    AND claim.task_key='arch007:producer-claim'
                    AND claim.content->'producer_claim'->>'config_version'=:config
                    AND claim.content->'producer_claim'->>'generation'=:generation
                    AND claim.content->'producer_claim'->>'producer_id'='internal-main')
                ORDER BY t.recorded_at,r.run_id LIMIT 100
            """)
    finally:
        engine.dispose()
    assert all(row["profile_sha256"] == profile_sha and row["cap"] == 50_000 for row in calls)
    report = {
        "from": since,
        "control": control,
        "producer": producer,
        "profile_sha256": profile_sha,
        "installed_total_caps": roles,
        "natural_synthesis_calls": calls,
    }
    print(json.dumps(report, ensure_ascii=False, default=str, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", required=True)
    args = parser.parse_args()
    cutoff = datetime.fromisoformat(args.since)
    if cutoff.tzinfo is None:
        parser.error("--since must include a timezone")
    verify(args.since)
