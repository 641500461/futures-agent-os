"""SYNTHETIC disposable PG: scoped data graph -> complete plan -> canonical owner.

No provider or market fixture in this file is live evidence or strategy promotion.
"""

from dataclasses import asdict, replace
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import sys

import pytest
from sqlalchemy import text

from test_arch_004_plan_owner_postgresql import setup, simulation_db  # noqa: F401
from test_arch_007_full_phase import Transport as PlanTransport, registry as plan_registry
from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator, canonical, digest
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseCoordinator
from futures_agent_os.agent_orchestration.arch_shadow import ShadowOwner, ShadowStore, build_shadow_workflow
from futures_agent_os.agent_orchestration.v3_durable import PostgresAutonomyWorkflowRepository, TriggerOrigin
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry
from futures_agent_os.shared_kernel import RecordedAt

sys.path.insert(0, str(Path(__file__).parents[1] / "contract"))
from test_arch_008_strategy_data_graph import graph  # noqa: E402
from test_arch_003_experts import Transport, MemoryJournal  # noqa: E402

URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    "fao_arch004_shadow_" not in URL, reason="requires dedicated fao_arch004_shadow_* disposable DB"
)


@pytest.mark.parametrize("fault", [None, "bound_research", "critic_provider", "stale_execution_quote"])
def test_scoped_contract_full_phase_and_canonical_owner(setup, tmp_path, fault):  # noqa: F811
    engine, runtime, old_intent, current, _ = setup
    market = current[0].market
    account = old_intent.plan.account_id
    binding = {
        "hypothesis_ref": "fixture:hypothesis",
        "strategy_ref": "strategy:test",
        "strategy_version": "1",
        "horizon": "fixture:horizon",
        "scope": {"instrument": old_intent.plan.instrument, "decision_scope": "research"},
    }

    class Provider(Transport):
        def __call__(self, request):
            if fault == "critic_provider" and "role=pre_trade_critic." in request["instructions"]:
                raise TimeoutError("SYNTHETIC mandatory provider failure")
            return super().__call__(request)

    provider = Provider(
        change={
            "main_select": {"research_binding": binding},
            "market_regime": {"decision": "DEFER"},
            "research": {"decision": "DEFER"},
        }
    )
    coordinator, snapshot, now, _ = graph(tmp_path, provider)
    snapshot.update(account_id=str(account), instrument=binding["scope"]["instrument"])
    snapshot["research_fields"]["quotes"]["instrument"] = snapshot["instrument"]
    for name in ("portfolio_facts", "risk_facts"):
        snapshot[name]["account_id"] = str(account)
    registry_root = json.loads(coordinator.registry.path.read_text())
    registry_root["activation"]["account_id"] = str(account)
    coordinator.registry.path.write_text(canonical(registry_root))
    declaration = coordinator.strategy_data_registry.contracts[0]
    declaration = replace(declaration, strategy_ref="strategy:test", instrument=snapshot["instrument"])
    policy = {**coordinator.execution_policy, "strategy_data_contracts": [asdict(declaration)]}
    coordinator = ExpertShadowCoordinator(coordinator.registry, provider, engine, policy)
    if fault == "bound_research":
        snapshot["research_experiment_results"] = [{"binding": binding, "verdict": "NEED_MORE_DATA"}]
    candidate = coordinator.run(snapshot, now, MemoryJournal(), "SYNTHETIC-data-owner")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    if fault in {"bound_research", "critic_provider"}:
        assert not candidate["candidate_ready"], candidate
        return
    assert candidate["candidate_ready"], candidate
    assert "market_regime" not in candidate["strategy_data_assessment"]["required_roles"]
    assert candidate["background_research_outcome"]["research"]["decision"] == "DEFER"
    assert not StrategyDataRegistry.from_policy(policy).assess(binding, snapshot)["gaps"]
    plan = replace(old_intent.plan, evidence_refs=(digest(snapshot),), snapshot_ref="sha256:" + digest(snapshot))
    intent = replace(old_intent, plan=plan, critic_plan_hash="")
    economic = {
        key: value
        for key, value in intent.payload().items()
        if key not in {"critic_ref", "portfolio_ref", "risk_analysis_ref", "critic_plan_hash"}
    }
    path = plan_registry(tmp_path, now, str(account))
    root = json.loads(path.read_text())
    root["activation"].update(decision_scope="research", strategy_ref="strategy:test")
    path.write_text(json.dumps(root))
    full = FullPhaseCoordinator(engine, path, PlanTransport(economic), execution_policy=policy)
    repository = PostgresAutonomyWorkflowRepository(engine)
    workflow = build_shadow_workflow(repository, ShadowOwner(repository, ShadowStore(engine), None, None))
    run = workflow.trigger(TriggerOrigin.SYSTEM, "SYNTHETIC-scoped-data:" + str(account), {"fixture": True})
    repository.claim(run.run_id, "SYNTHETIC-scoped-data", lease_seconds=180, now=now)
    complete = full.run(
        run_id=run.run_id,
        snapshot=snapshot,
        candidate=candidate,
        account_id=account,
        strategy_ref="strategy:test",
        decision_scope="research",
        now=now,
    )
    assert complete["decision"] == "FULL_PLAN", complete
    owner_now = datetime.now(UTC)
    if fault == "stale_execution_quote":
        from datetime import timedelta

        owner_now = max(owner_now, market.as_of.value + timedelta(seconds=31))
    result = runtime.submit_payload(
        "SYNTHETIC-data-contract-owner", complete["intent"], now=RecordedAt.from_datetime(owner_now)
    )
    if fault == "stale_execution_quote":
        assert result["outcome"] != "RESOLVED", result
    else:
        assert result["outcome"] == "RESOLVED", result
        assert result["order_id"]
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == (
            0 if fault else 1
        )
