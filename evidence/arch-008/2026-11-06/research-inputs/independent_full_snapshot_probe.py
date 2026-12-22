from copy import deepcopy
from pathlib import Path
import sys


def test_full_postgres_snapshot_and_compact_actual_graph_requests(tmp_path):
    sys.path[:0] = [
        str(Path("/Users/qiu/work/futures-agent-os/tests/integration")),
        str(Path("/Users/qiu/work/futures-agent-os/tests/contract")),
    ]
    import test_arch_003_shadow_postgresql as pg
    from test_arch_008_research_model_view import snapshot as bulky_snapshot
    from futures_agent_os.agent_orchestration.arch_shadow import digest
    from futures_agent_os.agent_orchestration.v3_durable import ReferenceKind, WorkflowRunStatus
    from sqlalchemy import text

    pg.DATABASE_URL = "postgresql+psycopg://qiu@/fao_arch005_shadow_review_current_20261106?host=/tmp"
    engine, now, event, data, transport, coordinator, repo, store, workflow, run = pg.setup(tmp_path)
    bulky = bulky_snapshot()
    for key in ("research_bars", "research_fields", "research_bar_coverage", "research_experiment_results"):
        data[key] = deepcopy(bulky[key])
    for field in data["research_fields"].values():
        field["available_at"] = now.isoformat()
    completed = workflow.run(run.run_id, "independent-review-compact", lease_seconds=180)
    assert completed.status is WorkflowRunStatus.DEFERRED
    original = store.artifact(run.run_id, ReferenceKind.SNAPSHOT)
    result = store.artifact(run.run_id, ReferenceKind.OPPORTUNITY_SCAN)
    assert len(original["research_bars"]) == 40
    assert len(original["research_fields"]["ohlcv"]["value"]) == 40
    assert len(original["research_experiment_results"]) == 121
    assert result["snapshot_sha256"] == digest(original)
    assert {"main_select", "main_synthesize", "market_regime", "research", "strategy"} <= set(transport.inputs)
    with engine.connect() as c:
        row = (
            c.execute(
                text("SELECT content,content_sha256 FROM agent_shadow.artifact WHERE run_id=:id AND kind='SNAPSHOT'"),
                {"id": run.run_id},
            )
            .mappings()
            .one()
        )
        assert row["content"] == original and row["content_sha256"] == digest(original)
        traces = (
            c.execute(
                text("SELECT task_key,content,request_sha256 FROM agent_shadow.expert_trace WHERE run_id=:id"),
                {"id": run.run_id},
            )
            .mappings()
            .all()
        )
        assert len(traces) == len(transport.inputs)
        for trace in traces:
            role = trace["task_key"]
            inputs = transport.inputs[role]
            compact = inputs["snapshot"]
            assert "research_bars" not in compact
            assert len(compact["research_data"]["bar_table"]["rows"]) == 40
            assert len(compact["research_experiment_results"]) == 121
            assert compact["model_view_binding"]["full_snapshot_sha256"] == digest(original)
            assert trace["content"]["input_sha256"] == digest(inputs)
            assert trace["request_sha256"] == digest({"input": inputs, "profile": result["bindings"][role]["profile"]})
            assert compact["portfolio_facts"] == original["portfolio_facts"]
            assert compact["risk_facts"] == original["risk_facts"]
    engine.dispose()
