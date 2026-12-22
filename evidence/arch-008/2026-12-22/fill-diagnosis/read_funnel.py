"""ARCH-008. Read a fixed cohort of natural workflows and their original inputs.
No external provider, order port, service control or write transaction.
"""

from datetime import datetime
import json
from pathlib import Path
import sys

from sqlalchemy import create_engine, text
from bar_timing import bar_timing

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
sys.path.insert(0, str(ROOT / "evidence/arch-008/2026-12-15/review-evidence"))
from observe import PAIR, CONTRACTS, SCOPE  # noqa: E402
from attribution import attribution  # noqa: E402

START = "2026-12-16T00:26:21+08:00"
END = "2026-12-22T11:07:00+08:00"
RUNS = """SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload->>'scheduled_for' AS slot,
r.trigger_payload->>'instrument' AS symbol,r.trigger_payload->>'account_id' AS account_ref,
CASE WHEN r.updated_at<:end THEN r.run_status END AS workflow
FROM agent_checkpoint.v3_autonomy_workflow_run r
WHERE r.created_at>=:start AND r.created_at<:end AND r.trigger_payload->>'decision_scope'=:scope
ORDER BY r.created_at,r.run_id"""
SNAP = """SELECT run_id,content AS snap FROM agent_shadow.artifact
WHERE run_id=ANY(:ids) AND kind='SNAPSHOT' AND recorded_at<:end"""
SCAN = """SELECT a.run_id,a.recorded_at,x.* FROM agent_shadow.artifact a
CROSS JOIN LATERAL jsonb_to_record(a.content) x(
decision text, failure_code text, candidate_ready boolean, internal_runtime jsonb, selection_dispatch jsonb,
strategy_data_assessment jsonb, strategy_data_assessments jsonb, deterministic_entry jsonb,
producer_claim jsonb, graph_budget jsonb, availability_issue jsonb, summary text)
WHERE a.run_id=ANY(:ids) AND a.kind='OPPORTUNITY_SCAN' AND a.recorded_at<:end"""
TRACE = """SELECT t.run_id,t.task_key,t.recorded_at,x.status,x.failure_code,x.validation_failure,x.timeout_classification,
x.availability_issue,x.implementation_kind,x.started_at,x.finished_at,x.budget,x.deadline,
x.timeout_provenance->>'wait_stage' AS wait_stage,
x.provider_receipt->>'status' AS provider,x.provider_receipt->>'model' AS model,
x.provider_receipt->>'reasoning_effort' AS effort, x.provider_receipt->>'latencyMs' AS ms,
x.provider_receipt#>>'{usage,totalTokens}' AS total_tokens, x.output->>'decision' AS decision,
x.output->>'critic_verdict' AS verdict, x.output->>'severity' AS severity,
CASE WHEN t.task_key<>'main_synthesize' THEN x.output->>'summary' END AS summary,
CASE WHEN t.task_key='strategy' THEN x.input#>'{snapshot,local_market_summary}' END AS market,
CASE WHEN t.task_key='strategy' THEN x.input#>'{snapshot,simulation_economics}' END AS econ,
CASE WHEN t.task_key='strategy' THEN x.input#>'{snapshot,window_evidence}' END AS win,
CASE WHEN t.task_key='strategy' THEN x.input#>'{snapshot,review_facts}' END AS review,
CASE WHEN t.task_key='strategy' THEN x.input#>>'{strategy_intent_contract,version}' END AS intent_format,
x.input#>>'{strategy_data_assessment,status}' AS eligibility,
CASE WHEN t.task_key='strategy' AND x.failure_code='ValueError' THEN x.provider_receipt#>>'{final_texts,0}' END AS raw,
CASE WHEN t.task_key='strategy' AND x.failure_code='ValueError' THEN x.input->'allowed_refs' END AS allowed,
CASE WHEN t.task_key='strategy' AND x.failure_code='ValueError' THEN x.input->'selected_research_binding' END AS binding
FROM agent_shadow.expert_trace t CROSS JOIN LATERAL jsonb_to_record(t.content) x(
status text, failure_code text,validation_failure jsonb,timeout_classification text,availability_issue jsonb,
implementation_kind text,started_at text,finished_at text,budget jsonb,deadline text,timeout_provenance jsonb,
provider_receipt jsonb, input jsonb, output jsonb)
WHERE t.run_id=ANY(:ids) AND t.task_key<>'arch007:producer-claim' AND t.recorded_at<:end"""
BARS = """SELECT instrument,metadata->>'duration_seconds' AS seconds,count(*) publications,
min(published_at) AS first,max(published_at) AS last FROM fao.research_bar_publication
WHERE published_at>=:start AND published_at<:end AND instrument IN ('DCE.LH2701','DCE.I2701')
GROUP BY 1,2 ORDER BY 1,2"""


def load(start=START, end=END):
    time = dict(start=datetime.fromisoformat(start), end=datetime.fromisoformat(end), scope=SCOPE)
    cfg = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    assert cfg["decision_scope"] == SCOPE and cfg["real_routing_enabled"] is False
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=45000"},
    )
    try:
        with db.connect() as c, c.begin():
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
            assert c.scalar(text("SHOW transaction_read_only")) == "on"
            assert time["start"] < time["end"] <= c.scalar(text("SELECT transaction_timestamp()"))
            data = {}
            for r in c.execute(text(RUNS), time).mappings():
                assert r.symbol in PAIR + CONTRACTS and r.account_ref == cfg["account_id"] and r.run_id not in data
                data[r.run_id] = dict(
                    symbol=r.symbol,
                    created_at=r.created_at,
                    slot=r.slot,
                    origin=r.trigger_origin,
                    workflow=r.workflow,
                    roles={},
                )
            assert data
            facts = attribution(c, time)["counts"]
            bars = [dict(x) for x in c.execute(text(BARS), time).mappings()]
            ids = list(data)
            for k, sql in [("snap", SNAP), ("roles", TRACE), ("scan", SCAN)]:
                for i in range(0, len(data), 80):
                    for row in c.execute(text(sql), dict(ids=ids[i : i + 80], end=time["end"])).mappings():
                        item = data[row.run_id]
                        if k == "roles":
                            assert row.task_key not in item[k]
                            item[k][row.task_key] = dict(row)
                        else:
                            assert k not in item
                            item[k] = row.snap if k == "snap" else dict(row)
                print("read", k, len(data), file=sys.stderr, flush=True)
            assert facts["workflow_runs"] == len(data) and facts["expert_traces"] == sum(
                len(x["roles"]) for x in data.values()
            )
            timing = bar_timing(c, data.values(), cfg["research_bars"])
            return dict(start=start, end=end, owner=facts, bars=bars, timing=timing, runs=list(data.values()))
    finally:
        db.dispose()
