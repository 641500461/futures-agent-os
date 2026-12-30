"""Reproduce the real read-only graph probe in the dedicated ARCH-003 database.

Requires the independently qualified/SHADOW-activated registry file. Historical
facts stay historical; this is not a fresh market/owner decision or live service.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from sqlalchemy import create_engine
from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry, ExpertShadowCoordinator
from futures_agent_os.agent_orchestration.arch_shadow import ShadowOwner, ShadowStore, build_shadow_workflow
from futures_agent_os.agent_orchestration.v3_durable import (
    PostgresAutonomyWorkflowRepository,
    StageCommand,
    TriggerOrigin,
    WorkflowStage,
    ReferenceKind,
)

url = "postgresql+psycopg://qiu@/fao_arch003_shadow_20261025_impl?host=/tmp"
engine = create_engine(url)
context = json.loads(Path("evidence/arch-003/frozen-research-context-2026-10-25.json").read_text())
snapshot = context["snapshot"]
registry = ExpertRegistry(Path("evidence/arch-003/provider-research-active-2026-10-25.json"))
repo, store = PostgresAutonomyWorkflowRepository(engine), ShadowStore(engine)


def transport(request):
    return OfficialCodexAppServerTransport(codex_bin=request["runner_binary"])(request)


policy = {
    "mode": "DETERMINISTIC",
    "registered": True,
    "policy_ref": "arch003:research-only-no-execution-policy",
    "version": 1,
    "scope": "RESEARCH_SHADOW_ONLY",
    "execution_authority": False,
}
coordinator = ExpertShadowCoordinator(registry, transport, engine, policy)
owner = ShadowOwner(repo, store, None, transport, expert_coordinator=coordinator)
workflow = build_shadow_workflow(repo, owner)
run = workflow.trigger(
    TriggerOrigin.SYSTEM,
    f"arch003:frozen-research-probe:{uuid4()}",
    {
        "source_context_ref": "evidence/arch-003/frozen-research-context-2026-10-25.json",
        "purpose": "RESEARCH",
        "not_current_market_cycle": True,
    },
)
now = datetime.now(UTC)
claimed = repo.claim(run.run_id, "arch003-frozen-provider-probe", lease_seconds=180, now=now)
command = StageCommand(
    run.run_id,
    WorkflowStage.OPPORTUNITY_SCAN,
    "frozen-research-probe",
    TriggerOrigin.SYSTEM,
    (),
    claimed.fencing_token,
    claimed.lease_owner,
)
result = coordinator(command, snapshot, now)
store.put_artifact(command, ReferenceKind.SNAPSHOT, snapshot)
store.put_artifact(command, ReferenceKind.OPPORTUNITY_SCAN, result)
output = {
    "kind": "REAL_LLM_FROZEN_RESEARCH_GRAPH_PROBE",
    "not_current_market_cycle": True,
    "workflow_run_id": str(run.run_id),
    "database": engine.url.database,
    "source_as_of": snapshot["snapshot_at"],
    "probe_started_at": now.isoformat(),
    "result": result,
    "checkpoint_note": "Research probe artifacts committed under fenced lease; not a completed service cycle or Bot delivery.",
}
Path("evidence/arch-003/provider-graph-probe-2026-10-25.json").write_text(json.dumps(output, indent=2) + "\n")
print(
    json.dumps(
        {
            "decision": result["decision"],
            "candidate_ready": result.get("candidate_ready"),
            "trace_roles": list(result["traces"]),
            "failure_code": result.get("failure_code"),
        }
    )
)
engine.dispose()
