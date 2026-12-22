"""Synthetic AG2612 close -> real empty-registry REVIEW/FREEZE wiring.

Canonical owner/ledger/worker/backend are real; market/research/model facts are
engineering fixtures. This is never a natural field trade or provider receipt.
"""

import json
import os
from uuid import uuid4
from dataclasses import replace
from decimal import Decimal
from datetime import datetime, UTC, timedelta
from types import SimpleNamespace
import pytest
from sqlalchemy import text
from test_grok_002_simulation_postgresql import db as simulation_db  # noqa:F401
from test_arch_008_current_daily import authority_for
from test_mvp_r_003_contracts import hypothesis as fixture_hypothesis
import test_market_snapshot_contracts as market_contract
from test_arch_004_plan_owner_postgresql import _authorities, _approve
from arch004_market_fixture import _market, at, reset_clock
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.arch_plan_runtime import (
    IsolatedPlanRuntime,
    ExecutionFacts,
    CanonicalExecutionFactsReader,
)
from futures_agent_os.decision import ProtectionIntent
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.execution_simulation.protection import ThesisInvalidationSpec
from futures_agent_os.learning_review.arch_learning import LearningWorker, digest
from futures_agent_os.research_experiment import current_ag_daily as current
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from run_arch007_learning_daemon import ExactRegisteredBackend
import run_arch007_learning_daemon as learning_daemon
from futures_agent_os.agent_orchestration.research_proposals import publish_proposal
from prepare_arch008_current_proposal import freeze_current_registration
import current_arch008_backend as native_backend
import run_arch_learning_worker as legacy_backend

pytestmark = pytest.mark.skipif(
    "fao_arch005_shadow_" not in os.environ.get("FAO_DATABASE_URL", ""),
    reason="explicit disposable ARCH005 DB required",
)


@pytest.fixture
def native_case(request, monkeypatch, tmp_path):
    db = request.getfixturevalue("simulation_db")
    original = market_contract.instrument()
    monkeypatch.setattr(market_contract, "instrument", lambda: replace(original, delivery_code="2612"))
    with db.begin() as c:
        for table in ("arch_learning_result", "arch_learning_freeze", "arch_learning_episode", "arch_trade_intent"):
            c.execute(text("DELETE FROM fao." + table))
        c.execute(text("DELETE FROM agent_shadow.learning_work"))
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,updated_at,request_id) VALUES(true,false,clock_timestamp(),'native-engineering') ON CONFLICT(singleton) DO UPDATE SET paused=false,stop_token=NULL"
            )
        )
    reset_clock()
    initial = _market(at(13), at(14))
    account = EntityId.new("simulation_account")
    sim = PersistentSimulation()
    with db.begin() as c:
        sim.initialize(c, account, initial.as_of)
        sim.consume_snapshot(c, initial, initial.as_of)
    base, mandate, binding, constitution, now, expires, _ = _authorities(
        db, initial, account, strategy_ref="grok-bot-discretionary-v1"
    )
    plan = replace(
        base,
        quantity=Decimal(1),
        entry_price=Decimal(6001),
        protection=ProtectionIntent(Decimal(5990), Decimal(1000), created_at=now),
    )
    intent = _approve(
        db,
        FullTradeIntent(
            plan,
            Decimal(5990),
            Decimal(6010),
            Decimal(1000),
            plan.plan_hash,
            "critic:fixture",
            "portfolio:fixture",
            "risk:fixture",
            ThesisInvalidationSpec("bid", "LT", Decimal(5995)),
        ),
    )
    facts = ExecutionFacts(initial, mandate, binding, constitution, True, True, "DAY")

    def reader(c, t):
        return CanonicalExecutionFactsReader(
            market_reader=lambda c, t: facts.market,
            mandate=mandate,
            binding=binding,
            constitution=constitution,
            qualified_run_versions=frozenset({binding.run_versions_hash}),
        )(c, t)

    runtime = IsolatedPlanRuntime(db, read_facts=reader)
    stamp = initial.as_of.value - timedelta(milliseconds=1)
    latest = stamp - timedelta(hours=1)
    ref = "research-bar:" + str(EntityId.new("dataset"))
    bars = [
        {
            "end": (latest - timedelta(days=39 - i)).isoformat(),
            "trading_date": (latest - timedelta(days=39 - i)).date().isoformat(),
            "provider_label_ns": str(i),
            "available_at": stamp.isoformat(),
            "ingested_at": stamp.isoformat(),
            "published_at": stamp.isoformat(),
            "source_ref": ref,
            "manifest_sha256": "a" * 64,
            "open": str(100 + i),
            "high": str(102 + i),
            "low": str(99 + i),
            "close": str(101 + i),
            "volume": "10",
            "open_oi": "100",
            "close_oi": "101",
        }
        for i in range(40)
    ]
    monkeypatch.setattr(
        current,
        "read_research_bars",
        lambda *args, **kwargs: {
            "research_bar_status": "READY",
            "research_bars": bars,
            "research_bar_permitted_uses": ["RESEARCH", "BACKTEST", "LOCAL_RAW_RETENTION"],
        },
    )
    source = current.build_current_daily_dataset(
        None,
        tmp_path,
        instrument="SHFE.AG2612",
        as_of=RecordedAt.from_datetime(stamp),
        latest_closed_at=RecordedAt.from_datetime(latest),
        calendar_ref="synthetic-calendar:current",
    )
    horizon = {
        "last_completed_close": latest.isoformat(),
        "target_close": (stamp + timedelta(hours=1)).isoformat(),
        "target_trading_date": stamp.date().isoformat(),
        "as_of": stamp.isoformat(),
        "calendar_sha256": "synthetic-calendar",
    }
    episode = current.issue_current_daily_episode(
        source,
        authority=authority_for(source),
        provider_contract_sha256="c" * 64,
        config=legacy_backend.governed.frozen._validation_config(),
        cost_assumption_ref="cost:synthetic-scenario",
        rule_ref="rule:synthetic",
        advisory_horizon=horizon,
    )
    hyp = replace(
        fixture_hypothesis("synthetic-native-current"),
        market_condition=episode.contract.market_state,
        primary_metric="signal_accuracy",
        parameters=(("direction", "FOLLOW"), ("threshold", format(episode.config.signal_threshold, "f"))),
        cost_assumption_ref=episode.contract.cost_ref.uri,
        supporting_evidence_refs=(episode.contract.market_snapshot_ref.uri,),
        strongest_counter_evidence_refs=(episode.contract.feature_ref.uri,),
    )
    stage = {
        "strategy_ref": "grok-bot-discretionary-v1",
        "strategy_version": "grok-bot-discretionary-v1",
        "decision_scope": "test-native-current",
        "derived_manifest_sha256": episode.contract.dataset_ref.content_sha256,
    }
    monkeypatch.setattr(native_backend, "load_current_stage", lambda path, digest: (stage, episode))
    monkeypatch.setattr(
        learning_daemon, "GovernedReplayBackend", lambda *args: pytest.fail("legacy template backend must not be used")
    )
    binding003, registration, prepared = freeze_current_registration(
        episode, hyp, stage, tmp_path / "synthetic-stage.json", "1" * 64
    )
    entry = {
        "research_binding": binding003,
        "registration": registration,
        "prepared": prepared,
        "native_receipt": {"response_id": "SYNTHETIC_NO_MODEL"},
        "prepared_at": stamp.isoformat(),
        "expires_at": horizon["target_close"],
    }
    run = uuid4()
    request = "arch007:" + str(run)
    registry = tmp_path / "empty-registry.json"
    registry.write_text(json.dumps({"schema_version": "arch007-learning-bindings/1", "entries": []}))
    backend = ExactRegisteredBackend(db, registry)
    monkeypatch.setattr(
        backend,
        "_entry",
        lambda *args, **kwargs: pytest.fail("original native snapshot must precede empty legacy registry"),
    )
    yield SimpleNamespace(
        db=db,
        runtime=runtime,
        initial=initial,
        intent=intent,
        run=run,
        request=request,
        entry=entry,
        backend=backend,
        clock=[stamp + timedelta(hours=2)],
    )
    with db.begin() as c:
        c.execute(text("DELETE FROM agent_shadow.artifact WHERE run_id=:run"), {"run": run})
        c.execute(text("UPDATE fao.grok_simulation_order SET reduction_request_key=NULL"))
        c.execute(text("DELETE FROM fao.arch_risk_reduction"))
        c.execute(text("DELETE FROM fao.arch_trade_intent"))
        c.execute(
            text("DELETE FROM agent_shadow.research_proposal WHERE account_id=:account"), {"account": str(account)}
        )


def persist_snapshot(case, include=True):
    with case.db.begin() as c:
        for kind, content in (
            ("SNAPSHOT", {"research_proposals": [case.entry] if include else []}),
            ("OPPORTUNITY_SCAN", {"research_result": {"research_binding": case.entry["research_binding"]}}),
        ):
            c.execute(
                text(
                    "INSERT INTO agent_shadow.artifact(run_id,kind,content,content_sha256) VALUES(:run,:kind,CAST(:content AS jsonb),:hash)"
                ),
                {"run": case.run, "kind": kind, "content": json.dumps(content), "hash": digest(content)},
            )


def close(case):
    outcome = case.runtime.submit(case.request, case.intent, now=RecordedAt.from_datetime(datetime.now(UTC)))
    assert outcome["outcome"] == "RESOLVED", outcome
    assert case.runtime.market_event(_market(at(15), at(16), same_rule_as=case.initial), now=at(16))
    assert case.runtime.market_event(
        _market(at(24), at(25), bid="5989", ask="5990", same_rule_as=case.initial), now=at(25)
    )


def test_real_closed_native_lot_review_freeze_with_empty_registry_and_expired_advisory(native_case):
    case = native_case
    persist_snapshot(case)
    close(case)
    worker = LearningWorker(case.db, case.backend, clock=lambda: case.clock[0])
    first = worker.step()
    assert first["phase"] == "REVIEW" and first["status"] == "COMMITTED"
    second = worker.step()
    assert second["phase"] == "FREEZE" and second["status"] == "COMMITTED", second
    with case.db.connect() as c:
        frozen = c.execute(text("SELECT frozen FROM fao.arch_learning_freeze")).scalar_one()
        assert frozen == case.entry["prepared"]
        source = (
            c.execute(
                text(
                    "SELECT content,content_sha256,recorded_at FROM agent_shadow.artifact WHERE run_id=:run AND kind='SNAPSHOT'"
                ),
                {"run": case.run},
            )
            .mappings()
            .one()
        )
        intent_at = c.execute(
            text("SELECT recorded_at FROM fao.arch_trade_intent WHERE request_key=:key"), {"key": case.request}
        ).scalar_one()
        entry_fill = c.execute(text("SELECT min(filled_at) FROM fao.grok_simulation_fill")).scalar_one()
        assert source["content_sha256"] == digest(source["content"])
        assert datetime.fromisoformat(case.entry["prepared_at"]) <= source["recorded_at"] <= intent_at <= entry_fill
        assert (
            datetime.fromisoformat(case.entry["prepared"]["advisory_horizon"]["as_of"])
            < datetime.fromisoformat(case.entry["expires_at"])
            < case.clock[0]
        )
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_result")).scalar_one() == 0
    # No experiment called, no late dataset refresh, no fresh registry lookup.
    assert frozen["registration"]["backend"] == "arch008-current-ag-daily/1"


def test_current_native_experiment_replays_same_frozen_synthetic_context_without_lesson_activation(
    native_case, monkeypatch
):
    case = native_case
    persist_snapshot(case)
    close(case)
    monkeypatch.setattr(
        native_backend.governed.frozen, "_master_secret", lambda: b"synthetic-engineering-key-only-000000"
    )
    worker = LearningWorker(case.db, case.backend, clock=lambda: case.clock[0])
    assert worker.step()["status"] == "COMMITTED"
    assert worker.step()["status"] == "COMMITTED"
    outcome = worker.step()
    assert outcome["phase"] == "EXPERIMENT" and outcome["status"] == "COMMITTED", outcome
    with case.db.connect() as c:
        result = c.execute(text("SELECT payload,assessment FROM fao.arch_learning_result")).mappings().one()
        assert result["payload"]["hypothesis"] == case.entry["prepared"]["hypothesis"]
        assert result["payload"]["plan"] == case.entry["prepared"]["plan"]
        assert result["payload"]["criterion_policy"] == case.entry["prepared"]["criterion_policy"]
        assert result["assessment"]["verdict"] in {"REJECT", "DEFER"}
        assert result["assessment"]["governance"]["activation_allowed"] is False


def test_closed_native_lot_without_pretrade_proposal_does_not_use_late_catalog(native_case, monkeypatch):
    case = native_case
    persist_snapshot(case, include=False)
    close(case)
    with case.db.begin() as c:
        publish_proposal(c, account_id=str(case.intent.plan.account_id), entry=case.entry)
    monkeypatch.setattr(
        case.backend, "_entry", ExactRegisteredBackend._entry.__get__(case.backend, ExactRegisteredBackend)
    )
    worker = LearningWorker(case.db, case.backend, clock=lambda: case.clock[0])
    assert worker.step()["status"] == "COMMITTED"
    result = worker.step()
    assert result["phase"] == "FREEZE" and result["status"] == "RETRY"
    with case.db.connect() as c:
        assert c.execute(text("SELECT count(*) FROM fao.arch_learning_freeze")).scalar_one() == 0
