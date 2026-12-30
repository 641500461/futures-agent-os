"""Independent full-phase governance/trace probes using actual isolated SQL.

Provider outputs here are explicit fixtures. Real role qualifications are
replayed separately from the coordinator's real provider receipts.
"""

import sys
import json
from pathlib import Path
from dataclasses import replace

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
from test_arch_007_full_phase_postgresql import setup as full_setup, helpers  # noqa: E402
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, invoke  # noqa: E402
from futures_agent_os.agent_orchestration.arch_shadow import digest  # noqa: E402


def test_actual_registry_replacement_after_final_model_reply_invalidates_old_reviews(tmp_path):
    engine, coordinator, transport, args = full_setup(tmp_path)
    original = coordinator.transport

    def provider(request):
        receipt = original(request)
        if "role=main_plan." in request["instructions"]:
            registry = json.loads(coordinator.registry.path.read_text())
            old = registry["profiles"]["strategy_plan"]
            profile = replace(FullPhaseProfile(**old["config"]), revision=2)
            qualified = invoke(profile, old["qualification"]["input"], helpers["Transport"]())
            assert qualified["status"] == "COMPLETED"
            registry["profiles"]["strategy_plan"] = {
                "config": qualified["profile"]["config"],
                "qualification": qualified,
            }
            registry["activation"]["profiles_sha256"] = digest(
                {role: entry["qualification"]["profile_sha256"] for role, entry in registry["profiles"].items()}
            )
            coordinator.registry.path.write_text(json.dumps(registry))
        return receipt

    coordinator.transport = provider
    result = coordinator.run(**args)
    assert result["decision"] == "DEFER" and result["intent"] is None
    assert result["reason"] == "FULL_PHASE_PROFILE_CHANGED"
    engine.dispose()


def test_candidate_ready_with_wrong_actual_snapshot_never_invokes_full_phase_model(tmp_path):
    engine, coordinator, transport, args = full_setup(tmp_path)
    args["candidate"]["snapshot_sha256"] = "0" * 64
    result = coordinator.run(**args)
    assert result["decision"] == "DEFER" and result["intent"] is None
    assert transport.calls == []
    engine.dispose()


def test_expired_workflow_lease_after_model_reply_cannot_commit_a_trace_or_review(tmp_path):
    engine, coordinator, transport, args = full_setup(tmp_path)
    original = coordinator.transport

    def provider(request):
        receipt = original(request)
        with engine.begin() as c:
            c.execute(
                text(
                    "UPDATE agent_checkpoint.v3_autonomy_workflow_run SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE run_id=:id"
                ),
                {"id": args["run_id"]},
            )
        return receipt

    coordinator.transport = provider
    result = coordinator.run(**args)
    assert result["decision"] == "DEFER" and result["intent"] is None
    with engine.connect() as c:
        assert (
            c.execute(
                text("SELECT count(*) FROM agent_shadow.expert_trace WHERE run_id=:id"), {"id": args["run_id"]}
            ).scalar_one()
            == 0
        )
        assert (
            c.execute(
                text(
                    "SELECT count(*) FROM agent_shadow.full_plan_review WHERE content->>'producer_run_ref' LIKE :prefix"
                ),
                {"prefix": "arch007:" + str(args["run_id"]) + ":%"},
            ).scalar_one()
            == 0
        )
    engine.dispose()
