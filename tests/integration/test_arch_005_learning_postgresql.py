"""Isolated canonical owners -> learning worker acceptance; no provider calls.

The contract fixture experiment here is explicitly precomputed. The separate
CLI evidence run executes the governed dataset/tools after its SQL freeze.
"""

import copy
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from futures_agent_os.learning_review.arch_learning import LearningWorker, read_learning_inputs, episode_source
from futures_agent_os.learning_review.grok_candidate_validation import hydrate_experiment
from test_arch_004_plan_owner_postgresql import setup as canonical_setup  # noqa: F401
from test_arch_004_plan_owner_postgresql import simulation_db  # noqa: F401
from arch004_market_fixture import _market, at

pytestmark = pytest.mark.skipif(not os.environ.get("FAO_DATABASE_URL"), reason="requires disposable ARCH005 PostgreSQL")
ROOT = Path(__file__).resolve().parents[2]


class FixtureExperiment:
    """Contract fixture only; never presented as freshly executed research."""

    def __init__(self):
        self.payload = json.loads((ROOT / "evidence/grok-006/official-shfe-experiment-2026-09-23.json").read_text())
        self.fail = False
        self.runs = 0

    def prepare(self, source):
        hypothesis, _, _, _ = hydrate_experiment(self.payload)
        return {
            "hypothesis": self.payload["hypothesis"],
            "plan": self.payload["plan"],
            "dataset_manifest_sha256": self.payload["dataset_manifest_sha256"],
            "research_instrument": self.payload["instrument"],
            "research_episode_id": self.payload["research_episode_id"],
            "tradable": False,
            "promotion_allowed": False,
            "binding": {
                "hypothesis_ref": hypothesis.identity,
                "strategy_ref": source["strategy_ref"],
                "strategy_version": "test-v1",
                "scope": {"instrument": source["instrument"], "decision_scope": "test-research"},
                "horizon": "daily-close",
            },
        }

    def run(self, frozen):
        self.runs += 1
        if self.fail:
            raise TimeoutError("injected experiment failure")
        return copy.deepcopy(self.payload)


@pytest.fixture
def learning(request):
    db, runtime, intent, current, sim = request.getfixturevalue("canonical_setup")
    with db.begin() as c:
        c.execute(text("DELETE FROM agent_shadow.learning_work"))
        c.execute(text("DELETE FROM fao.arch_learning_result"))
        c.execute(text("DELETE FROM fao.arch_learning_freeze"))
        c.execute(text("DELETE FROM fao.arch_learning_episode"))
    clock = [at(30).value]
    backend = FixtureExperiment()
    worker = LearningWorker(db, backend, clock=lambda: clock[0], retry_seconds=1)
    yield db, runtime, intent, current, sim, worker, backend, clock


def close_trade(learning, *, zero=False, partial=False):
    db, runtime, intent, current, sim, worker, backend, clock = learning
    initial = current[0].market
    if partial:
        from decimal import Decimal
        from futures_agent_os.accounting_settlement.persistent_simulation import ContinuousSimulationConfig
        from futures_agent_os.shared_kernel import canonical_sha256

        config = ContinuousSimulationConfig(maximum_lots_per_contract=Decimal(4))
        with db.begin() as c:
            c.execute(
                text("UPDATE fao.grok_simulation_account SET config=CAST(:config AS jsonb),config_sha256=:hash"),
                {"config": json.dumps(config.payload()), "hash": canonical_sha256(config.payload())},
            )
    assert runtime.submit("arch005-plan", intent, now=initial.as_of)["outcome"] == "RESOLVED"
    entry = _market(at(15), at(16), same_rule_as=initial, ask_size="2" if partial else "1")
    assert len(runtime.market_event(entry, now=entry.as_of)) == 1
    if zero:
        # Canonical risk reduction close can close at the original entry price.
        from futures_agent_os.decision.risk_reduction import RiskReductionRequest, ProtectionTriggerKind
        from futures_agent_os.shared_kernel import EntityId
        from decimal import Decimal

        with db.connect() as c:
            lot = c.execute(text("SELECT * FROM fao.grok_simulation_lot")).mappings().one()
        request = RiskReductionRequest(
            EntityId.new("reduction_request"),
            EntityId("position_lot", lot["lot_id"]),
            lot["position_version"],
            Decimal(0),
            None,
            ProtectionTriggerKind.THESIS_INVALIDATION,
            "arch005-zero-exit",
            at(17),
            source_ref="test:zero-pnl",
        )
        quote = _market(at(17), at(18), bid="6001", ask="6002", same_rule_as=entry)
        assert runtime.submit_reduction(request, market=quote, now=quote.as_of)["outcome"] == "VALIDATED"
        exit_market = _market(at(19), at(20), bid="6001", ask="6002", same_rule_as=entry)
    else:
        exit_market = _market(
            at(17), at(18), bid="5988", ask="5990", same_rule_as=entry, bid_size="1" if partial else "2"
        )
    runtime.market_event(exit_market, now=exit_market.as_of)
    return exit_market


def test_canonical_close_review_freeze_result_pit_replay_and_no_source_mutation(learning):
    db, runtime, intent, current, sim, worker, backend, clock = learning
    close_trade(learning)
    with db.connect() as c:
        source_before = c.execute(text("SELECT cash,realized_pnl,fees FROM fao.grok_simulation_account")).one()
    assert [worker.step()["phase"] for _ in range(3)] == ["REVIEW", "FREEZE", "EXPERIMENT"]
    assert worker.step() is None
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 1
        assert c.execute(text("SELECT phase FROM agent_shadow.learning_work")).scalar_one() == "COMPLETE"
        account = str(intent.plan.account_id)
        assert (
            read_learning_inputs(
                c, account_id=account, instrument=intent.plan.instrument, as_of=clock[0] - timedelta(seconds=1)
            )
            == []
        )
        inputs = read_learning_inputs(c, account_id=account, instrument=intent.plan.instrument, as_of=clock[0])
        assert len(inputs) == 1 and inputs[0]["verdict"] == "REJECT"
        assert inputs[0]["governance"]["activation_allowed"] is False
        assert inputs[0]["binding"]["strategy_version"] == "test-v1"
        episode = c.execute(text("SELECT * FROM fao.arch_learning_episode")).mappings().one()
        assert episode["source"] == episode_source(c, episode["episode_key"])
        assert source_before == c.execute(text("SELECT cash,realized_pnl,fees FROM fao.grok_simulation_account")).one()
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_freeze")).scalar_one() == 1
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 1


def test_zero_gross_pnl_close_is_reviewable_with_fee_only_ledger(learning):
    db, _, _, _, _, worker, _, _ = learning
    close_trade(learning, zero=True)
    assert worker.step()["status"] == "COMMITTED"
    with db.connect() as c:
        source = c.execute(text("SELECT source FROM fao.arch_learning_episode")).scalar_one()
        assert source["realized_pnl"] == "0" and len(source["ledger"]) == 2


def test_partial_exit_waits_then_recovers_final_close(learning):
    db, runtime, intent, current, sim, worker, backend, clock = learning
    # One of two filled lots exits; remaining lot prevents fabricated review.
    prior = close_trade(learning, partial=True)
    assert worker.step()["status"] == "RETRY"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 0
    clock[0] += timedelta(seconds=2)
    final = _market(at(19), at(20), bid="5988", ask="5990", same_rule_as=prior)
    runtime.market_event(final, now=final.as_of)
    assert worker.step()["status"] == "COMMITTED"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_episode")).scalar_one() == 1


def test_experiment_failure_retry_restart_preserves_freeze_and_protection_independence(learning):
    db, runtime, _, _, _, worker, backend, clock = learning
    final = close_trade(learning)
    assert worker.step()["status"] == "COMMITTED"
    assert worker.step()["status"] == "COMMITTED"
    with db.connect() as c:
        frozen = c.execute(text("SELECT frozen_sha256 FROM fao.arch_learning_freeze")).scalar_one()
    backend.fail = True
    assert worker.step()["status"] == "RETRY"
    # A failed experiment never changes the fill return/market consumer path.
    assert runtime.market_event(final, now=final.as_of) == ()
    backend.fail = False
    clock[0] += timedelta(seconds=2)
    restarted = LearningWorker(db, backend, clock=lambda: clock[0], retry_seconds=1)
    assert restarted.step()["status"] == "COMMITTED"
    with db.connect() as c:
        assert c.execute(text("SELECT frozen_sha256 FROM fao.arch_learning_freeze")).scalar_one() == frozen
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 1


def test_workers_concurrent_discovery_and_processing_exactly_once(learning):
    db, _, _, _, _, worker, backend, clock = learning
    close_trade(learning)
    other = LearningWorker(db, backend, clock=lambda: clock[0])
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda w: w.step(), [worker, other]))
    assert any(r and r["status"] == "COMMITTED" for r in results)
    for _ in range(4):
        worker.step()
    with db.connect() as c:
        for table in ("episode", "freeze", "result"):
            assert c.execute(text(f"SELECT count(*) FROM fao.arch_learning_{table}")).scalar_one() == 1


def test_expired_worker_cannot_commit_and_restart_reclaims_generation(learning):
    db, _, _, _, _, worker, backend, clock = learning
    close_trade(learning)
    worker.discover()
    claim = worker._claim()
    with db.connect() as c:
        source = episode_source(c, claim["episode_key"])
    clock[0] += timedelta(seconds=301)
    newer = LearningWorker(db, backend, clock=lambda: clock[0])
    assert newer.step()["status"] == "COMMITTED"
    with pytest.raises(ValueError, match="STALE_LEARNING_LEASE"):
        worker._commit(claim, source, worker._review(source))


def test_changed_frozen_design_cannot_commit_result(learning):
    db, _, _, _, _, worker, backend, _ = learning
    close_trade(learning)
    worker.step()
    worker.step()
    backend.payload["plan"]["window"] = "modified after freeze"
    assert worker.step()["status"] == "RETRY"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 0


def test_review_failure_does_not_run_experiment_or_rewrite_business_facts(learning, monkeypatch):
    db, runtime, _, _, _, worker, backend, clock = learning
    market = close_trade(learning)
    import futures_agent_os.learning_review.arch_learning as module

    original = module.episode_source
    monkeypatch.setattr(module, "episode_source", lambda *_: (_ for _ in ()).throw(ValueError("missing source probe")))
    assert worker.step()["status"] == "RETRY"
    assert backend.runs == 0
    assert runtime.market_event(market, now=market.as_of) == ()
    monkeypatch.setattr(module, "episode_source", original)
    clock[0] += timedelta(seconds=2)
    assert worker.step()["status"] == "COMMITTED"


def test_result_after_lease_expiry_is_discarded_then_replayed(learning):
    db, _, _, _, _, worker, backend, clock = learning
    close_trade(learning)
    worker.step()
    worker.step()
    original = backend.run

    def late(frozen):
        payload = original(frozen)
        clock[0] += timedelta(seconds=301)
        return payload

    backend.run = late
    assert worker.step()["status"] == "RETRY"
    with db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 0
    backend.run = original
    clock[0] += timedelta(seconds=2)
    assert worker.step()["status"] == "COMMITTED"


@pytest.mark.skipif(not os.environ.get("FAO_ARCH005_GOVERNED_EVIDENCE_DIR"), reason="explicit governed evidence run")
def test_governed_five_tool_replay_after_durable_freeze(learning):
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from run_arch_learning_worker import GovernedReplayBackend

    db, runtime, intent, current, sim, _, _, clock = learning
    close_trade(learning)
    registration = {
        "instrument": intent.plan.instrument,
        "strategy_ref": intent.plan.strategy_ref,
        "strategy_version": "arch005-synthetic-engineering-v1",
        "decision_scope": "test-research",
        "horizon": "daily-close",
        "research_episode_id": "r003-ag-uptrend",
    }
    backend = GovernedReplayBackend(registration)
    worker = LearningWorker(db, backend, clock=lambda: clock[0])
    outcomes = []
    for _ in range(3):
        outcomes.append(worker.step())
        assert outcomes[-1]["status"] == "COMMITTED", outcomes
    with db.connect() as c:
        episode = dict(c.execute(text("SELECT * FROM fao.arch_learning_episode")).mappings().one())
        frozen = dict(c.execute(text("SELECT * FROM fao.arch_learning_freeze")).mappings().one())
        result = dict(c.execute(text("SELECT * FROM fao.arch_learning_result")).mappings().one())
        assert frozen["frozen_at"] <= result["recorded_at"]
        assert result["payload"]["hypothesis"] == frozen["frozen"]["hypothesis"]
        assert result["payload"]["plan"] == frozen["frozen"]["plan"]
        assert result["payload"] == backend.run(frozen["frozen"])
        state = sim.state(c)
        inputs = read_learning_inputs(
            c, account_id=str(intent.plan.account_id), instrument=intent.plan.instrument, as_of=clock[0]
        )
    target = Path(os.environ["FAO_ARCH005_GOVERNED_EVIDENCE_DIR"])
    target.mkdir(parents=True, exist_ok=True)
    evidence = {
        "scope": "ISOLATED_SYNTHETIC_CANONICAL_TRADE_AND_GOVERNED_REAL_HISTORICAL_RESEARCH",
        "real_model_call": False,
        "producer": "DETERMINISTIC_GROK006_FIVE_TOOL_REPLAY",
        "outcomes": outcomes,
        "registration": registration,
        "episode": episode,
        "freeze": frozen,
        "result": result,
        "research_inputs": inputs,
        "business_state": {
            "cash": str(state.cash),
            "realized_pnl": str(state.realized_pnl),
            "fees": str(state.fees),
            "positions": state.positions,
            "conservation_residual": str(state.conservation_residual),
        },
    }
    (target / "canonical-learning-chain.json").write_text(json.dumps(evidence, default=str, indent=2) + "\n")
    (target / "registration.json").write_text(json.dumps(registration, indent=2) + "\n")


def test_reader_window_preserves_exact_total_and_most_recent_results(learning):
    db, _, intent, _, _, worker, _, clock = learning
    close_trade(learning)
    for _ in range(3):
        assert worker.step()["status"] == "COMMITTED"
    with db.begin() as c:
        original = c.execute(text("SELECT episode_key FROM fao.arch_learning_episode")).scalar_one()
        # Reader-only budget fixtures; these are never canonical lifecycle proof.
        for index in range(100):
            params = {
                "key": f"reader-budget-fixture:{index:03}",
                "original": original,
                "ref": f"reader-budget-result:{index:03}",
                "now": clock[0] + timedelta(seconds=index + 1),
            }
            c.execute(
                text("""INSERT INTO fao.arch_learning_episode
                SELECT :key,account_id,instrument,source,source_sha256,review,reflection,reviewed_at
                FROM fao.arch_learning_episode WHERE episode_key=:original"""),
                params,
            )
            c.execute(
                text("""INSERT INTO fao.arch_learning_freeze
                SELECT :key,frozen,frozen_sha256,frozen_at FROM fao.arch_learning_freeze
                WHERE episode_key=:original"""),
                params,
            )
            c.execute(
                text("""INSERT INTO fao.arch_learning_result
                SELECT :key,:ref,payload,assessment,:now FROM fao.arch_learning_result
                WHERE episode_key=:original"""),
                params,
            )
        inputs = read_learning_inputs(
            c,
            account_id=str(intent.plan.account_id),
            instrument=intent.plan.instrument,
            as_of=clock[0] + timedelta(seconds=101),
        )
        assert len(inputs) == 100 and all(item["selection_total_count"] == 101 for item in inputs)
        assert inputs[0]["result_ref"] == "reader-budget-result:000"
        assert inputs[-1]["result_ref"] == "reader-budget-result:099"
