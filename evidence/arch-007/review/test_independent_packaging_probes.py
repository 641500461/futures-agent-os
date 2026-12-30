"""Independent packaging checks; real canonical close, synthetic Agent binding."""

import json
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tests" / "integration"))
sys.path.insert(0, str(ROOT / "tests" / "contract"))
sys.path.insert(0, str(ROOT / "scripts"))
from test_arch_004_plan_owner_postgresql import setup as canonical_setup, simulation_db  # noqa: E402,F401
from arch004_market_fixture import _market, at  # noqa: E402
from run_arch007_learning_daemon import ExactRegisteredBackend  # noqa: E402
from futures_agent_os.learning_review.arch_learning import LearningWorker  # noqa: E402
from futures_agent_os.agent_orchestration.arch_shadow import digest  # noqa: E402
import run_arch007_learning_daemon as daemon  # noqa: E402


@pytest.mark.parametrize("binding_case", ["missing", "wrong_template"])
def test_closed_canonical_episode_review_survives_missing_or_wrong_original_binding(
    request, tmp_path, monkeypatch, binding_case
):
    db, runtime, intent, current, sim = request.getfixturevalue("canonical_setup")
    with db.begin() as c:
        for table in [
            "agent_shadow.learning_work",
            "fao.arch_learning_result",
            "fao.arch_learning_freeze",
            "fao.arch_learning_episode",
        ]:
            c.execute(text("DELETE FROM " + table))
    run = uuid4()
    key = "arch007:" + str(run)
    result = runtime.submit(key, intent, now=current[0].market.as_of)
    assert result["outcome"] == "RESOLVED"
    entry = _market(at(15), at(16), same_rule_as=current[0].market)
    assert len(runtime.market_event(entry, now=entry.as_of)) == 1
    stop = _market(at(17), at(18), bid="5988", ask="5990", same_rule_as=entry)
    assert len(runtime.market_event(stop, now=stop.as_of)) == 1
    binding = {
        "hypothesis_ref": "original-main-thesis",
        "strategy_ref": intent.plan.strategy_ref,
        "strategy_version": "actual-original-version",
        "scope": {"instrument": intent.plan.instrument, "decision_scope": "test"},
        "horizon": "intraday",
    }
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema_version": "arch007-learning-bindings/1", "entries": []}))
    prepares = []
    if binding_case == "wrong_template":
        artifact = {"research_result": {"research_binding": binding}}
        with db.begin() as c:
            c.execute(
                text(
                    "INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256) VALUES(:run,'OPPORTUNITY_SCAN',CAST(:value AS jsonb),:sha)"
                ),
                {"run": run, "value": json.dumps(artifact), "sha": digest(artifact)},
            )
        registry.write_text(
            json.dumps(
                {
                    "schema_version": "arch007-learning-bindings/1",
                    "entries": [
                        {"research_binding": binding, "registration": {"fixture": "explicitly-wrong-template"}}
                    ],
                }
            )
        )

        class WrongTemplateSentinel:
            def __init__(self, registration):
                pass

            def prepare(self, source):
                prepares.append(True)
                return {"binding": {**binding, "hypothesis_ref": "old-r003-template"}}

        monkeypatch.setattr(daemon, "GovernedReplayBackend", WrongTemplateSentinel)
    worker = LearningWorker(db, ExactRegisteredBackend(db, registry), clock=lambda: at(30).value, retry_seconds=1)
    assert worker.step()["phase"] == "REVIEW"
    result = worker.step()
    assert result["phase"] == "FREEZE" and result["status"] == "RETRY"
    with db.connect() as c:
        row = c.execute(text("SELECT phase,last_error FROM agent_shadow.learning_work")).mappings().one()
        assert row["phase"] == "FREEZE" and "NEED_MORE_DATA:" in row["last_error"]
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 1
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_freeze")).scalar_one() == 0
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 0
        assert sim.state(c).positions == () and sim.state(c).conservation_residual == 0
    assert len(prepares) == (1 if binding_case == "wrong_template" else 0)
