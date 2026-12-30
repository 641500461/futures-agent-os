"""Read new-process selected inputs and provider traces; no runtime mutations."""

from pathlib import Path
import json
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[4]
OUT = Path(__file__).resolve().parent
QUERIES = {
    "service": "SELECT status,started_at,heartbeat_at,last_quote_at,now() cutoff FROM fao.grok_simulation_service WHERE singleton",
    "control": "SELECT paused,stop_token IS NOT NULL stop_fence_present FROM fao.grok_operator_control WHERE singleton",
    "selected_windows": "SELECT DISTINCT ON (a.content->>'instrument') a.run_id,a.recorded_at,a.content->>'instrument' instrument,a.content->>'snapshot_at' snapshot_at,a.content->'quote_records' quote_records,a.content->'research_quote_window' research_window FROM agent_shadow.artifact a WHERE a.kind='SNAPSHOT' AND a.content->>'decision_scope'=:scope AND a.content->>'account_id' IN (:typed,:account) AND a.content ? 'research_quote_window' AND a.recorded_at>=(SELECT started_at FROM fao.grok_simulation_service WHERE singleton) ORDER BY a.content->>'instrument',a.recorded_at DESC",
    "new_provider_calls": "SELECT t.run_id,t.task_key,t.recorded_at,r.trigger_payload->>'instrument' instrument,t.content->>'status' status,t.content->>'failure_code' failure_code,t.content->'output'->>'summary' summary,t.content->'output'->'unknowns' unknowns,t.content->'input'->'snapshot'->'research_quote_window' research_window,t.content->'provider_receipt'->'usage' usage FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id) WHERE r.trigger_payload->>'decision_scope'=:scope AND r.trigger_payload->>'account_id' IN (:typed,:account) AND t.content->>'implementation_kind'='LLM_PROVIDER' AND t.recorded_at>=(SELECT started_at FROM fao.grok_simulation_service WHERE singleton) ORDER BY t.recorded_at DESC LIMIT 16",
}


def observe():
    baseline = json.loads((OUT / "baseline.json").read_text())
    with create_engine("postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp").connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        c.execute(text("SET LOCAL statement_timeout='10s'"))
        p = dict(
            scope="main-lh-i-simulation",
            typed="simulation_account_00000000-0000-7636-a58b-971d39e5c4f2",
            account="00000000-0000-7636-a58b-971d39e5c4f2",
        )
        result = {k: [dict(r) for r in c.execute(text(q), p).mappings()] for k, q in QUERIES.items()}
        result["fingerprints"] = {
            t: dict(
                c.execute(
                    text(
                        f"SELECT count(*) n,md5(COALESCE(string_agg(row_to_json(t)::text, E'\\n' ORDER BY row_to_json(t)::text),'')) fingerprint FROM {t} t"
                    )
                )
                .mappings()
                .one()
            )
            for t in baseline["fingerprints"]
        }
    result["protected_facts_unchanged"] = result["fingerprints"] == baseline["fingerprints"]
    (OUT / "new-process-observation.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    print(
        json.dumps(
            {
                "service": result["service"],
                "control": result["control"],
                "selected_windows": [
                    dict(
                        instrument=r["instrument"],
                        recorded_at=r["recorded_at"],
                        samples=len(r["research_window"]["records"]),
                        status=r["research_window"]["status"],
                    )
                    for r in result["selected_windows"]
                ],
                "calls": [
                    dict(
                        instrument=r["instrument"],
                        role=r["task_key"],
                        status=r["status"],
                        failure=r["failure_code"],
                        samples=len(r["research_window"]["records"]) if r["research_window"] else None,
                    )
                    for r in result["new_provider_calls"]
                ],
                "protected_facts_unchanged": result["protected_facts_unchanged"],
            },
            ensure_ascii=False,
            default=str,
        )
    )


if __name__ == "__main__":
    observe()
