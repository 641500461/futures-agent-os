"""LOCAL_ONLY deterministic status/topology replay; no provider, DB, or owner.

Recorded topology and Strategy status are retained, while typed PIT refs and
budgets are isolated fixtures. This does not replay inference or prove trading.
"""

import importlib.util
import hashlib
import json
from pathlib import Path
from futures_agent_os.agent_orchestration import (
    AgentRoleId,
    ArtifactKind,
    ParallelTaskStatus,
    StructuredParallelOrchestrator,
)

ROOT = Path(__file__).resolve().parents[5]
OUT = Path(__file__).resolve().parent
SOURCE = (
    OUT.parent
    / "watch-g5/runs/3347f1dc-10d5-5417-8850-e8c74b607db2/4c5ca9013b33506cc618135f129139c5aec3231b6dc93b0763d192f5ebe8f914.json"
)
spec = importlib.util.spec_from_file_location(
    "parallel_fixtures", ROOT / "tests/contract/test_v3_008_structured_parallel.py"
)
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)
record = json.loads(SOURCE.read_text())
scan = next(a["content"] for a in record["artifacts"] if a["kind"] == "OPPORTUNITY_SCAN")
recorded = scan["fan_in"]["executions"]
tasks = tuple(
    helpers._task(
        item["task"]["task_key"],
        AgentRoleId(item["task"]["role"]),
        ArtifactKind(item["task"]["output_kind"]),
        dependencies=tuple(item["task"]["dependencies"]),
    )
    for item in recorded
)
called = []


def worker(task, token, meter):
    called.append(task.task_key)
    if task.task_key != "strategy":
        raise KeyError("strategy")
    return helpers._output(task, status=ParallelTaskStatus.DEFERRED)


result = StructuredParallelOrchestrator().run(helpers._plan(tasks, max_rounds=7), {t.task_key: worker for t in tasks})
observed = {
    item.task.task_key: dict(
        status=item.status.value, reason=item.reason, tokens=item.usage.tokens, compute_units=item.usage.compute_units
    )
    for item in result.executions
}
assert called == ["strategy"]
assert observed["strategy"]["status"] == "DEFERRED"
assert all(observed[role]["status"] == "SKIPPED" for role in ("pre_trade_critic", "portfolio", "risk_analyst"))
report = dict(
    classification="ISOLATED_RECORDED_TOPOLOGY_AND_STATUS_REPLAY_NOT_MODEL_OR_FIELD_VALIDATION",
    source=str(SOURCE),
    source_sha256=hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
    source_run_id=record["run_id"],
    recorded={item["task"]["task_key"]: dict(status=item["status"], reason=item["reason"]) for item in recorded},
    after=observed,
    worker_calls=called,
    source_model_calls_added=0,
    db_calls=0,
    owner_calls=0,
)
(OUT / "recorded-topology-replay.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps(report, indent=2))
