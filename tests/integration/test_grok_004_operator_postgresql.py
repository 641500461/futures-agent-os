"""GROK-004 command inbox, restricted CLI, worker, and owner acceptance."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

import futures_agent_os.accounting_settlement.persistent_simulation as persistent_simulation_module
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.adapters.grok_operator import (
    OperatorError,
    OperatorPort,
    OperatorProcessor,
    _proposal as _bot_proposal,
)
from futures_agent_os.adapters.tqsdk_owner_gate import (
    GROK_SIM_STRATEGY_VERSION,
    OwnerPlanResult,
    OwnerPlanPolicy,
    owner_materialize_trade_plan,
)
from futures_agent_os.cli import main
from futures_agent_os.portfolio_risk import RiskConstitution
from futures_agent_os.reference_market_data import (
    ContractRuleRegistry,
    ContractRuleResolver,
    Exchange,
    Instrument,
    MarketSnapshot,
    TradingCalendar,
    Variety,
    contract_rule_registry_content_sha256,
    trading_calendar_content_sha256,
)
from futures_agent_os.shared_kernel import EntityId, RecordedAt

from test_grok_002_simulation_postgresql import _market, _proposal as _legacy_proposal, at

DATABASE_URL = os.environ.get("FAO_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="requires isolated PostgreSQL via FAO_DATABASE_URL")


def test_operator_parse_errors_keep_versioned_json_contract(capsys):
    assert main(["operator", "tasks", "complete", "--request-id", "missing-input"]) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    response = json.loads(captured.out)
    assert response["protocol_version"] == "grok-operator-v1"
    assert response["request_id"] == "missing-input"
    assert response["status"] == "FAILED"
    assert response["error_code"] == "INVALID_ARGUMENTS"


@pytest.fixture
def db():
    assert DATABASE_URL
    engine = create_engine(DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(text("DELETE FROM fao.grok_operator_context_by_instrument"))
        for table in ("work", "review", "context", "control", "outbox", "task", "command"):
            connection.execute(text(f"DELETE FROM fao.grok_operator_{table}"))
        connection.execute(text("DELETE FROM fao.grok_simulation_outage"))
        connection.execute(text("DELETE FROM fao.grok_simulation_service"))
        if connection.execute(text("SELECT to_regclass('fao.grok_daily_price_limit') IS NOT NULL")).scalar_one():
            connection.execute(text("DELETE FROM fao.grok_daily_price_limit_conflict"))
            connection.execute(text("DELETE FROM fao.grok_daily_price_limit"))
        for table in (
            "equity_mark",
            "market_mark",
            "ledger",
            "lot",
            "fill",
            "market_event",
            "decision",
            "order",
            "account",
        ):
            connection.execute(text(f"DELETE FROM fao.grok_simulation_{table}"))
    try:
        yield engine
    finally:
        engine.dispose()


def _other_instrument(market: MarketSnapshot, delivery_code: str) -> MarketSnapshot:
    original = market.rule_resolution.rule
    instrument = replace(original.instrument, delivery_code=delivery_code)
    observation = replace(
        market.observations[0], observation_id=EntityId.new("market_observation"), reference=instrument
    )
    rule = replace(original, rule_id=EntityId.new("contract_rule"), instrument=instrument)
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"),
        1,
        (rule,),
        contract_rule_registry_content_sha256((rule,)),
    )
    resolved = ContractRuleResolver(registry).resolve(
        instrument, market.trading_date_resolution.trading_date, market.as_of
    )
    return MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        market.as_of,
        market.trading_date_resolution,
        market.trading_calendar,
        (observation,),
        (replace(market.reference_resolutions[0], target=instrument, alias=instrument.reference_id),),
        registry,
        resolved,
        replace(market.dataset_manifest, instrument_universe=(instrument.reference_id,)),
        market.schema_version,
        market.quality_policy,
        market.intended_purpose,
    )


def _other_product(market: MarketSnapshot, variety_code: str, delivery_code: str) -> MarketSnapshot:
    original = market.rule_resolution.rule
    variety = Variety(Exchange.SHFE, variety_code, f"synthetic {variety_code} contract")
    instrument = Instrument(variety, delivery_code)
    observation = replace(
        market.observations[0], observation_id=EntityId.new("market_observation"), reference=instrument
    )
    rule = replace(original, rule_id=EntityId.new("contract_rule"), instrument=instrument)
    registry = ContractRuleRegistry(
        EntityId.new("contract_rule_registry"),
        1,
        (rule,),
        contract_rule_registry_content_sha256((rule,)),
    )
    schedule = replace(
        market.trading_date_resolution.schedule,
        variety=variety,
        revision_id=EntityId.new("trading_calendar_revision"),
    )
    schedules = market.trading_calendar.schedules + (schedule,)
    calendar = TradingCalendar(
        EntityId.new("trading_calendar"),
        2,
        schedules,
        market.trading_calendar.closures,
        market.trading_calendar.reference_events,
        trading_calendar_content_sha256(
            schedules, market.trading_calendar.closures, market.trading_calendar.reference_events
        ),
    )
    trading_date = replace(market.trading_date_resolution, schedule=schedule, calendar_ref=calendar.ref)
    resolved = ContractRuleResolver(registry).resolve(instrument, trading_date.trading_date, market.as_of)
    return MarketSnapshot.freeze(
        EntityId.new("market_snapshot"),
        market.as_of,
        trading_date,
        calendar,
        (observation,),
        (replace(market.reference_resolutions[0], target=instrument, alias=instrument.reference_id),),
        registry,
        resolved,
        replace(market.dataset_manifest, instrument_universe=(instrument.reference_id,)),
        market.schema_version,
        market.quality_policy,
        market.intended_purpose,
    )


def test_cli_inbox_worker_account_replay_conflict_and_task_outbox(db, tmp_path, capsys):
    source = tmp_path / "init.json"
    source.write_text("{}", encoding="utf-8")
    args = [
        "operator",
        "--database-url",
        DATABASE_URL,
        "account",
        "init",
        "--request-id",
        "bootstrap-1",
        "--input",
        str(source),
    ]
    assert main(args) == 0
    queued = json.loads(capsys.readouterr().out)
    assert queued["protocol_version"] == "grok-operator-v1"
    assert queued["status"] == "PENDING"
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_account")).scalar_one() == 0
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert OperatorProcessor().process_pending(connection) == 1
    assert main(args) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "COMPLETED"
    assert replay["result"]["task_id"] == queued["result"]["task_id"]
    task_args = [
        "operator",
        "--database-url",
        DATABASE_URL,
        "tasks",
        "status",
        "--task-id",
        queued["result"]["task_id"],
    ]
    assert main(task_args) == 0
    task = json.loads(capsys.readouterr().out)
    assert task["result"]["cash"] == "1000000"
    assert main(["operator", "--database-url", DATABASE_URL, "account", "status"]) == 0
    account = json.loads(capsys.readouterr().out)
    assert account["result"]["cash"] == "1000000"
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_account")).scalar_one() == 1
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_outbox")).scalar_one() == 1
    with db.begin() as connection:
        with pytest.raises(OperatorError, match="different content") as error:
            OperatorPort().submit(connection, "pause", "bootstrap-1", {})
        assert error.value.code == "IDEMPOTENCY_CONFLICT"


def test_cli_errors_are_one_versioned_json_object(db, tmp_path, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text('{"amount":1.5}', encoding="utf-8")
    code = main(
        [
            "operator",
            "--database-url",
            DATABASE_URL,
            "proposal",
            "submit",
            "--request-id",
            "bad-float",
            "--input",
            str(bad),
        ]
    )
    assert code == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    response = json.loads(lines[0])
    assert response == {
        "protocol_version": "grok-operator-v1",
        "request_id": "bad-float",
        "status": "FAILED",
        "result": {"message": "JSON numbers with decimals must use strings"},
        "error_code": "INVALID_INPUT",
    }
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_command")).scalar_one() == 0


def test_pause_resume_and_restricted_runtime_grants(db):
    port = OperatorPort()
    worker = OperatorProcessor()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        assert port.submit(connection, "pause", "pause-1", {})["status"] == "PENDING"
        with pytest.raises(DBAPIError):
            with connection.begin_nested():
                connection.execute(text("UPDATE fao.grok_simulation_account SET cash=0"))
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert worker.process_pending(connection) == 1
        assert worker.paused(connection) is True
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        port.submit(connection, "resume", "resume-1", {})
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert worker.process_pending(connection) == 1
        assert worker.paused(connection) is False
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_outbox")).scalar_one() == 2


def test_proposal_is_bound_to_live_snapshot_and_owner_risk(db):
    market = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    port = OperatorPort()
    worker = OperatorProcessor(snapshot_provider=lambda: market, constitution=constitution)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        port.submit(connection, "account.init", "init-proposal", {})
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        worker.process_pending(connection, now=market.as_of.value)
        worker.publish_context(connection, market, market.as_of.value)
        connection.execute(
            text("""DELETE FROM fao.grok_learning_strategy_baseline
            WHERE strategy_ref=ANY(:refs)"""),
            {"refs": ["strategy-version://" + suffix * 64 for suffix in ("f", "1", "2")]},
        )
        connection.execute(
            text("""DELETE FROM fao.grok_learning_experiment
            WHERE content_sha256=ANY(:shas)"""),
            {"shas": [suffix * 64 for suffix in ("e", "1", "2")]},
        )
        connection.execute(
            text("""INSERT INTO fao.grok_learning_experiment
            (content_sha256,research_episode_id,instrument,dataset_manifest_sha256,source_code_ref,
             verdict,payload,recorded_at) VALUES (:sha,'lineage-test',:instrument,:sha,'test:source',
             'REJECT','{}',:at)"""),
            {
                "sha": "e" * 64,
                "instrument": market.rule_resolution.rule.instrument.reference_id,
                "at": market.as_of.value - timedelta(minutes=2),
            },
        )
        connection.execute(
            text("""INSERT INTO fao.grok_learning_strategy_baseline
            (strategy_ref,experiment_sha256,hypothesis_ref,plan_ref,instrument,
             dataset_manifest_sha256,source_code_ref,registered_at)
             VALUES (:ref,:sha,'test:hypothesis','test:plan',:instrument,:sha,'test:source',:at)"""),
            {
                "ref": "strategy-version://" + "f" * 64,
                "sha": "e" * 64,
                "instrument": market.rule_resolution.rule.instrument.reference_id,
                "at": market.as_of.value - timedelta(minutes=1),
            },
        )
        for suffix, instrument, registered_at in (
            ("1", "SHFE.other2606", market.as_of.value - timedelta(minutes=1)),
            ("2", market.rule_resolution.rule.instrument.reference_id, market.as_of.value + timedelta(minutes=1)),
        ):
            connection.execute(
                text("""INSERT INTO fao.grok_learning_experiment
                (content_sha256,research_episode_id,instrument,dataset_manifest_sha256,source_code_ref,
                 verdict,payload,recorded_at) VALUES (:sha,'lineage-negative',:instrument,:sha,
                 'test:source','REJECT','{}',:at)"""),
                {"sha": suffix * 64, "instrument": instrument, "at": registered_at},
            )
            connection.execute(
                text("""INSERT INTO fao.grok_learning_strategy_baseline
                (strategy_ref,experiment_sha256,hypothesis_ref,plan_ref,instrument,
                 dataset_manifest_sha256,source_code_ref,registered_at)
                 VALUES (:ref,:sha,'test:hypothesis','test:plan',:instrument,:sha,'test:source',:at)"""),
                {
                    "ref": "strategy-version://" + suffix * 64,
                    "sha": suffix * 64,
                    "instrument": instrument,
                    "at": registered_at,
                },
            )
    payload = {
        "snapshot_id": str(market.snapshot_id),
        "snapshot_sha256": market.expected_content_sha256,
        "action": "OPEN",
        "direction": "SHORT",
        "strategy_version": "grok-bot-discretionary-v1",
        "research_baseline_ref": "strategy-version://" + "f" * 64,
        "thesis": "Bot research supports a short thesis despite bid depth",
        "invalidation": "fresh imbalance disappears",
        "target_risk": "100",
        "exit_intent": "owner protected exit",
        "stop_condition": "owner stop",
        "max_loss": "100",
        "target_exposure": "1",
    }
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        context = port.context(connection)
        assert context["result"]["snapshot_sha256"] == payload["snapshot_sha256"]
        port.submit(connection, "proposal.submit", "proposal-1", payload)
        with pytest.raises(OperatorError) as conflict:
            port.submit(connection, "proposal.submit", "proposal-1", dict(payload, direction="LONG"))
        assert conflict.value.code == "IDEMPOTENCY_CONFLICT"
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert worker.process_pending(connection, now=market.as_of.value) == 1
    with db.connect() as connection:
        task = port.task(connection, str(EntityId.deterministic("operator_task", "proposal-1")))
        assert task["status"] == "COMPLETED"
        assert task["result"]["decision"] == "TRADE"
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
        direction = connection.execute(text("SELECT direction FROM fao.grok_simulation_order")).scalar_one()
        assert direction == "SHORT"  # Quote depth favors LONG; owner preserves Bot intent.
        lineage = connection.execute(
            text("SELECT proposal_direction,strategy_version,research_baseline_ref FROM fao.grok_simulation_decision")
        ).one()
        assert lineage == ("SHORT", "grok-bot-discretionary-v1", "strategy-version://" + "f" * 64)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_fill")).scalar_one() == 0
    stale = dict(payload, snapshot_sha256="0" * 64)
    with db.begin() as connection:
        port.submit(connection, "proposal.submit", "proposal-stale", stale)
    with db.begin() as connection:
        worker.process_pending(connection, now=market.as_of.value)
    with db.connect() as connection:
        failed = connection.execute(
            text("SELECT error_code FROM fao.grok_operator_command WHERE request_id='proposal-stale'")
        )
        assert failed.scalar_one() == "SNAPSHOT_MISMATCH"
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
    with db.begin() as connection:
        for suffix, request in (("0", "unknown"), ("1", "wrong-instrument"), ("2", "future")):
            port.submit(
                connection,
                "proposal.submit",
                "proposal-" + request + "-baseline",
                dict(payload, research_baseline_ref="strategy-version://" + suffix * 64),
            )
    with db.begin() as connection:
        worker.process_pending(connection, now=market.as_of.value)
        errors = connection.execute(
            text("""SELECT request_id,error_code FROM fao.grok_operator_command
            WHERE request_id LIKE 'proposal-%-baseline' ORDER BY request_id""")
        ).all()
        assert len(errors) == 3 and {code for _, code in errors} == {"BASELINE_NOT_REGISTERED"}
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 1
        connection.execute(text("DELETE FROM fao.grok_simulation_decision"))
        connection.execute(text("DELETE FROM fao.grok_simulation_order"))
        for suffix in ("f", "1", "2"):
            connection.execute(
                text("DELETE FROM fao.grok_learning_strategy_baseline WHERE strategy_ref=:ref"),
                {"ref": "strategy-version://" + suffix * 64},
            )
        for suffix in ("e", "1", "2"):
            connection.execute(
                text("DELETE FROM fao.grok_learning_experiment WHERE content_sha256=:sha"), {"sha": suffix * 64}
            )


def test_owner_rejects_draft_without_governed_version_and_candidate_with_bot_version(db):
    market = _market(at(13), at(14))
    account = EntityId.new("simulation_account")
    draft = _bot_proposal(
        {
            "snapshot_id": str(market.snapshot_id),
            "snapshot_sha256": market.expected_content_sha256,
            "action": "OPEN",
            "direction": "SHORT",
            "strategy_version": GROK_SIM_STRATEGY_VERSION,
            "thesis": "Bot short thesis",
            "invalidation": "Research invalidated",
            "target_risk": "100",
            "exit_intent": "Protected exit",
            "stop_condition": "Owner stop",
            "max_loss": "100",
            "target_exposure": "1",
        },
        market,
        market.as_of.value,
    )
    legacy = _legacy_proposal(market)
    approved_policy = OwnerPlanPolicy(strategy_ref=GROK_SIM_STRATEGY_VERSION)
    with pytest.raises(ValueError, match="code-approved simulation strategy version"):
        owner_materialize_trade_plan(draft, market, account_id=account, now=market.as_of)
    with pytest.raises(ValueError, match="legacy candidate cannot claim"):
        owner_materialize_trade_plan(legacy, market, account_id=account, now=market.as_of, policy=approved_policy)
    approved = owner_materialize_trade_plan(draft, market, account_id=account, now=market.as_of, policy=approved_policy)
    assert approved.plan is not None
    assert approved.plan.direction.value == "SHORT" and approved.plan.strategy_ref == GROK_SIM_STRATEGY_VERSION

    service = PersistentSimulation()
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, account, market.as_of)
        for suffix, proposal, version, baseline in (
            ("draft-missing", draft, None, None),
            ("draft-unknown", draft, "unreviewed-v2", None),
            ("candidate-versioned", legacy, GROK_SIM_STRATEGY_VERSION, None),
            ("candidate-baseline", legacy, None, "strategy-version://" + "0" * 64),
            ("draft-unknown-baseline", draft, GROK_SIM_STRATEGY_VERSION, "strategy-version://" + "0" * 64),
        ):
            with pytest.raises(ValueError):
                service.accept_proposal(
                    connection,
                    request_key=suffix,
                    proposal=proposal,
                    snapshot=market,
                    constitution=constitution,
                    now=market.as_of,
                    strategy_version=version,
                    research_baseline_ref=baseline,
                )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_decision")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


@pytest.mark.parametrize("with_baseline", [False, True])
def test_versioned_open_without_owner_plan_persists_defer_without_trade_lineage(db, monkeypatch, with_baseline):
    market = _market(at(13), at(14))
    draft = _bot_proposal(
        {
            "snapshot_id": str(market.snapshot_id),
            "snapshot_sha256": market.expected_content_sha256,
            "action": "OPEN",
            "direction": "SHORT",
            "strategy_version": GROK_SIM_STRATEGY_VERSION,
            "thesis": "Bot short thesis",
            "invalidation": "Research invalidated",
            "target_risk": "100",
            "exit_intent": "Protected exit",
            "stop_condition": "Owner stop",
            "max_loss": "100",
            "target_exposure": "1",
        },
        market,
        market.as_of.value,
    )

    def no_plan(*_args, **_kwargs):
        return OwnerPlanResult(None, "OWNER_DEFER", draft.content_sha256(), "sha256:" + market.expected_content_sha256)

    monkeypatch.setattr(persistent_simulation_module, "owner_materialize_trade_plan", no_plan)
    service = PersistentSimulation()
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        service.initialize(connection, EntityId.new("simulation_account"), market.as_of)
        baseline_ref = "strategy-version://" + "d" * 64 if with_baseline else None
        if baseline_ref is not None:
            connection.execute(
                text("""INSERT INTO fao.grok_learning_experiment
                    (content_sha256,research_episode_id,instrument,dataset_manifest_sha256,source_code_ref,
                     verdict,payload,recorded_at) VALUES (:sha,'defer-lineage',:instrument,:sha,'test:source',
                     'REJECT','{}',:at)"""),
                {
                    "sha": "d" * 64,
                    "instrument": market.rule_resolution.rule.instrument.reference_id,
                    "at": market.as_of.value - timedelta(minutes=2),
                },
            )
            connection.execute(
                text("""INSERT INTO fao.grok_learning_strategy_baseline
                    (strategy_ref,experiment_sha256,hypothesis_ref,plan_ref,instrument,
                     dataset_manifest_sha256,source_code_ref,registered_at)
                    VALUES (:ref,:sha,'test:hypothesis','test:plan',:instrument,:sha,'test:source',:at)"""),
                {
                    "ref": baseline_ref,
                    "sha": "d" * 64,
                    "instrument": market.rule_resolution.rule.instrument.reference_id,
                    "at": market.as_of.value - timedelta(minutes=1),
                },
            )
        kwargs = dict(
            request_key="deferred-versioned-open",
            proposal=draft,
            snapshot=market,
            constitution=constitution,
            now=market.as_of,
            strategy_version=GROK_SIM_STRATEGY_VERSION,
            research_baseline_ref=baseline_ref,
        )
        assert service.accept_proposal(connection, **kwargs) is None
        assert service.accept_proposal(connection, **kwargs) is None
        if baseline_ref is not None:
            with pytest.raises(ValueError, match="request key reused"):
                service.accept_proposal(connection, **dict(kwargs, research_baseline_ref=None))
        assert connection.execute(
            text("""SELECT decision, order_id, proposal_direction, strategy_version, research_baseline_ref
                FROM fao.grok_simulation_decision WHERE request_key=:key"""),
            {"key": "deferred-versioned-open"},
        ).one() == ("DEFER", None, None, None, None)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        if baseline_ref is not None:
            connection.execute(
                text("DELETE FROM fao.grok_learning_strategy_baseline WHERE strategy_ref=:ref"),
                {"ref": baseline_ref},
            )
            connection.execute(
                text("DELETE FROM fao.grok_learning_experiment WHERE content_sha256=:sha"), {"sha": "d" * 64}
            )


def test_context_selects_claimed_instrument_and_owner_resolves_its_snapshot(db, capsys):
    first = _market(at(13), at(14))
    second_time = RecordedAt.from_datetime(first.as_of.value + timedelta(seconds=20))
    second = _other_instrument(_market(at(13), second_time), "2607")
    snapshots = {str(item.snapshot_id): item for item in (first, second)}
    worker = OperatorProcessor(
        snapshot_provider=lambda: second,
        snapshot_resolver=snapshots.get,
        constitution=RiskConstitution(
            "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
        ),
    )
    port = OperatorPort()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        worker.simulation.initialize(connection, EntityId.new("simulation_account"), first.as_of)
        worker.publish_context(connection, first, first.as_of.value)
        worker.publish_context(connection, second, second.as_of.value)
        assert (
            connection.execute(text("SELECT count(*) FROM fao.grok_operator_context_by_instrument")).scalar_one() == 2
        )
    read_at = first.as_of.value + timedelta(seconds=25)
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        assert port.context(connection, now=read_at)["result"]["snapshot_id"] == str(second.snapshot_id)
        claimed = port.context(connection, instrument="SHFE.ag2606", now=read_at)["result"]
        assert claimed["snapshot_id"] == str(first.snapshot_id)
        assert claimed["snapshot_sha256"] == first.expected_content_sha256
        assert claimed["proposal_eligible"] is True
        assert port.context(connection, instrument="SHFE.AG2607", now=read_at)["result"]["snapshot_id"] == str(
            second.snapshot_id
        )
        with pytest.raises(OperatorError) as missing:
            port.context(connection, instrument="SHFE.AG2608", now=read_at)
        assert missing.value.code == "SNAPSHOT_UNAVAILABLE"
        with pytest.raises(OperatorError) as invalid:
            port.context(connection, instrument="KQ.m@SHFE.AG", now=read_at)
        assert invalid.value.code == "INVALID_INSTRUMENT"
    assert main(["operator", "--database-url", DATABASE_URL, "proposal", "context", "--instrument", "SHFE.ag2606"]) == 0
    assert json.loads(capsys.readouterr().out)["result"]["snapshot_id"] == str(first.snapshot_id)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        port.submit(
            connection,
            "proposal.submit",
            "claimed-instrument-no-trade",
            {
                "snapshot_id": claimed["snapshot_id"],
                "snapshot_sha256": claimed["snapshot_sha256"],
                "action": "NO_TRADE",
                "reason": "The claimed contract has insufficient independent evidence",
            },
            read_at,
        )
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert worker.process_pending(connection, now=read_at) == 1
        assert (
            connection.execute(
                text("SELECT snapshot_sha256 FROM fao.grok_simulation_decision WHERE request_key=:key"),
                {"key": "claimed-instrument-no-trade"},
            ).scalar_one()
            == first.expected_content_sha256
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        stale = port.context(connection, instrument="SHFE.AG2606", now=read_at + timedelta(seconds=6))["result"]
        fresh = port.context(connection, instrument="SHFE.AG2607", now=read_at + timedelta(seconds=6))["result"]
        assert stale["stale"] is True and stale["proposal_eligible"] is False
        assert stale["ineligibility_reason"] == "SNAPSHOT_STALE"
        assert fresh["stale"] is False and fresh["proposal_eligible"] is True
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_outage (started_at,symbol,reason)
            VALUES (:now,'KQ.m@SHFE.au','CAPTURE_UNAVAILABLE')"""),
            {"now": read_at},
        )
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        assert port.context(connection, instrument="SHFE.AG2607", now=read_at)["result"]["proposal_eligible"]
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_outage (started_at,symbol,reason)
            VALUES (:now,'KQ.m@SHFE.ag','CAPTURE_UNAVAILABLE')"""),
            {"now": read_at},
        )
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        unavailable = port.context(connection, instrument="SHFE.AG2607", now=read_at)["result"]
        assert unavailable["proposal_eligible"] is False
        assert unavailable["ineligibility_reason"] == "CONTRACT_FEED_OUTAGE"


def test_ag_au_alternating_context_survives_ag_outage_and_reconnect(db):
    baseline = at(14).value

    def ag(seconds: int) -> MarketSnapshot:
        return _other_instrument(
            _market(at(13), RecordedAt.from_datetime(baseline + timedelta(seconds=seconds))), "2610"
        )

    def au(seconds: int) -> MarketSnapshot:
        return _other_product(
            _market(at(13), RecordedAt.from_datetime(baseline + timedelta(seconds=seconds))), "AU", "2612"
        )

    ag_first, au_first, ag_second, au_second = ag(0), au(5), ag(10), au(15)
    worker = OperatorProcessor()
    port = OperatorPort()
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        for item in (ag_first, au_first, ag_second, au_second):
            assert item.eligible_for(item.intended_purpose) is None
            worker.publish_context(connection, item, item.as_of.value)
        assert (
            connection.execute(text("SELECT count(*) FROM fao.grok_operator_context_by_instrument")).scalar_one() == 2
        )
    claim_at = baseline + timedelta(seconds=16)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        port.submit(connection, "tasks.claim", "claim-ag-after-au-quote", {"kind": "RESEARCH_CONTEXT"}, claim_at)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        assert worker.process_pending(connection, now=claim_at) == 1
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        claim = port.task(connection, str(EntityId.deterministic("operator_task", "claim-ag-after-au-quote")))
        instrument = claim["result"]["work"]["payload"]["instrument"]
        assert instrument == "SHFE.AG2610"
        assert port.context(connection, now=claim_at)["result"]["snapshot_id"] == str(au_second.snapshot_id)
        claimed_context = port.context(connection, instrument=instrument, now=claim_at)["result"]
        assert claimed_context["snapshot_id"] == str(ag_second.snapshot_id)
        assert claimed_context["proposal_eligible"] is True
        assert port.context(connection, instrument="SHFE.au2612", now=claim_at)["result"]["snapshot_id"] == str(
            au_second.snapshot_id
        )
    outage_at = baseline + timedelta(seconds=17)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("""INSERT INTO fao.grok_simulation_outage (started_at,symbol,reason)
            VALUES (:now,'KQ.m@SHFE.ag','CAPTURE_UNAVAILABLE')"""),
            {"now": outage_at},
        )
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        blocked_ag = port.context(connection, instrument=instrument, now=outage_at)["result"]
        continuing_au = port.context(connection, instrument="SHFE.AU2612", now=outage_at)["result"]
        assert blocked_ag["proposal_eligible"] is False
        assert blocked_ag["ineligibility_reason"] == "CONTRACT_FEED_OUTAGE"
        assert continuing_au["proposal_eligible"] is True
        assert continuing_au["snapshot_id"] == str(au_second.snapshot_id)
    au_during_outage = au(19)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        worker.publish_context(connection, au_during_outage, au_during_outage.as_of.value)
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        assert port.context(connection, instrument="SHFE.AU2612", now=au_during_outage.as_of.value)["result"][
            "snapshot_id"
        ] == str(au_during_outage.snapshot_id)
        assert (
            port.context(connection, instrument=instrument, now=au_during_outage.as_of.value)["result"][
                "ineligibility_reason"
            ]
            == "CONTRACT_FEED_OUTAGE"
        )
    recovered = ag(20)
    with db.begin() as connection:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
        connection.execute(
            text("""UPDATE fao.grok_simulation_outage
            SET ended_at=:now,recovered_snapshot_id=:snapshot WHERE symbol='KQ.m@SHFE.ag' AND ended_at IS NULL"""),
            {"now": recovered.as_of.value, "snapshot": recovered.snapshot_id.value},
        )
        worker.publish_context(connection, recovered, recovered.as_of.value)
    read_at = baseline + timedelta(seconds=21)
    with db.connect() as connection:
        connection.execute(text("SET LOCAL ROLE fao_runtime"))
        ag_context = port.context(connection, instrument=instrument, now=read_at)["result"]
        au_context = port.context(connection, instrument="SHFE.AU2612", now=read_at)["result"]
        assert ag_context["snapshot_id"] == str(recovered.snapshot_id)
        assert ag_context["proposal_eligible"] is True
        assert au_context["snapshot_id"] == str(au_during_outage.snapshot_id)
        assert au_context["proposal_eligible"] is True


def test_no_trade_records_owner_decision_even_while_opening_is_paused(db):
    market = _market(at(13), at(14))
    constitution = RiskConstitution(
        "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
    )
    port = OperatorPort()
    worker = OperatorProcessor(snapshot_provider=lambda: market, constitution=constitution)
    with db.begin() as connection:
        port.submit(connection, "account.init", "init-no-trade", {})
        port.submit(connection, "pause", "pause-before-no-trade", {})
    with db.begin() as connection:
        worker.process_pending(connection, now=market.as_of.value)
        assert worker.paused(connection)
    payload = {
        "snapshot_id": str(market.snapshot_id),
        "snapshot_sha256": market.expected_content_sha256,
        "action": "NO_TRADE",
        "reason": "No defensible edge",
    }
    with db.begin() as connection:
        port.submit(connection, "proposal.submit", "no-trade-1", payload)
    with db.begin() as connection:
        assert worker.process_pending(connection, now=market.as_of.value) == 1
    with db.connect() as connection:
        assert (
            port.task(connection, str(EntityId.deterministic("operator_task", "no-trade-1")))["result"]["decision"]
            == "NO_TRADE"
        )
        assert (
            connection.execute(
                text("SELECT decision FROM fao.grok_simulation_decision WHERE request_key='no-trade-1'")
            ).scalar_one()
            == "NO_TRADE"
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0


def test_bot_work_claim_complete_replay_and_lease_fencing(db, tmp_path, capsys):
    market = _market(at(13), at(14))
    port = OperatorPort()
    worker = OperatorProcessor()
    with db.begin() as connection:
        worker.publish_context(connection, market, market.as_of.value)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_work")).scalar_one() == 1
        assert port.status(connection, now=market.as_of.value)["result"]["pending_research_work"] == 1
    source = tmp_path / "claim.json"
    source.write_text('{"kind":"RESEARCH_CONTEXT"}', encoding="utf-8")
    args = [
        "operator",
        "--database-url",
        DATABASE_URL,
        "tasks",
        "claim",
        "--request-id",
        "claim-1",
        "--input",
        str(source),
    ]
    assert main(args) == 0
    queued = json.loads(capsys.readouterr().out)
    assert queued["status"] == "PENDING"
    with db.begin() as connection:
        worker.process_pending(connection, now=market.as_of.value)
    with db.connect() as connection:
        claim = port.task(connection, queued["result"]["task_id"])
        assert claim["status"] == "COMPLETED"
        work = claim["result"]["work"]
        assert work["kind"] == "RESEARCH_CONTEXT"
        assert work["payload"]["snapshot_id"] == str(market.snapshot_id)
    assert main(args) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["result"]["task_id"] == queued["result"]["task_id"]
    with db.begin() as connection:
        port.submit(connection, "tasks.claim", "claim-empty", {"kind": "RESEARCH_CONTEXT"}, market.as_of.value)
        worker.process_pending(connection, now=market.as_of.value)
        empty = port.task(connection, str(EntityId.deterministic("operator_task", "claim-empty")))
        assert empty["result"]["work"] is None
        port.submit(
            connection,
            "tasks.complete",
            "complete-1",
            {"work_id": work["work_id"], "claim_request_id": "claim-1", "outcome": {"decision": "NO_TRADE"}},
            market.as_of.value,
        )
        worker.process_pending(connection, now=market.as_of.value)
        assert (
            connection.execute(
                text("SELECT error_code FROM fao.grok_operator_command WHERE request_id='complete-1'"),
            ).scalar_one()
            == "PROPOSAL_REQUIRED"
        )
        port.submit(
            connection,
            "tasks.fail",
            "late-fail-1",
            {"work_id": work["work_id"], "claim_request_id": "claim-1", "outcome": {"reason": "late"}},
            market.as_of.value,
        )
        worker.process_pending(connection, now=market.as_of.value)
        assert (
            connection.execute(
                text("SELECT error_code FROM fao.grok_operator_command WHERE request_id='late-fail-1'")
            ).scalar_one()
            is None
        )
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_operator_work WHERE work_id=:id"),
                {"id": EntityId.parse(work["work_id"]).value},
            ).scalar_one()
            == "FAILED"
        )
        port.submit(
            connection,
            "tasks.complete",
            "complete-after-fail",
            {
                "work_id": work["work_id"],
                "claim_request_id": "claim-1",
                "outcome": {"proposal_request_id": "missing-proposal"},
            },
            market.as_of.value,
        )
        worker.process_pending(connection, now=market.as_of.value)
        assert (
            connection.execute(
                text("SELECT error_code FROM fao.grok_operator_command WHERE request_id='complete-after-fail'")
            ).scalar_one()
            == "WORK_CLAIM_EXPIRED"
        )


def _claimed_research(db):
    market = _market(at(13), at(14))
    port = OperatorPort()
    worker = OperatorProcessor(
        snapshot_resolver=lambda snapshot_id: market if snapshot_id == str(market.snapshot_id) else None,
        constitution=RiskConstitution(
            "grok-test", 1, "a" * 64, Decimal("500"), Decimal("10000"), Decimal("10"), Decimal("0.2")
        ),
    )
    with db.begin() as connection:
        worker.simulation.initialize(connection, EntityId.new("simulation_account"), market.as_of)
        worker.publish_context(connection, market, market.as_of.value)
        port.submit(connection, "tasks.claim", "claim-research", {"kind": "RESEARCH_CONTEXT"}, market.as_of.value)
        worker.process_pending(connection, now=market.as_of.value)
        work = port.task(connection, str(EntityId.deterministic("operator_task", "claim-research")))["result"]["work"]
    return market, port, worker, work


def _submit_research_proposal(db, port, worker, market, request_id, submitted_at):
    with db.begin() as connection:
        port.submit(
            connection,
            "proposal.submit",
            request_id,
            {
                "snapshot_id": str(market.snapshot_id),
                "snapshot_sha256": market.expected_content_sha256,
                "action": "NO_TRADE",
                "reason": "No defensible edge",
            },
            submitted_at,
        )
        worker.process_pending(connection, now=submitted_at)


def _finish_research(db, port, worker, work, request_id, proposal_request_id, submitted_at):
    with db.begin() as connection:
        port.submit(
            connection,
            "tasks.complete",
            request_id,
            {
                "work_id": work["work_id"],
                "claim_request_id": work["claim_request_id"],
                "outcome": {"proposal_request_id": proposal_request_id, "summary": "Reviewed qualified quote"},
            },
            submitted_at,
        )
        worker.process_pending(connection, now=submitted_at)
        return port.task(connection, str(EntityId.deterministic("operator_task", request_id)))


def test_research_completion_requires_persisted_decision_for_claimed_contract_and_day(db):
    market, port, worker, work = _claimed_research(db)
    base = market.as_of.value
    missing = _finish_research(db, port, worker, work, "complete-missing", "missing-proposal", base)
    assert missing["status"] == "FAILED" and missing["error_code"] == "PROPOSAL_REQUIRED"

    # A queued proposal is not a decision, even when its request ID is known.
    with db.begin() as connection:
        port.submit(
            connection,
            "proposal.submit",
            "pending-proposal",
            {
                "snapshot_id": str(market.snapshot_id),
                "snapshot_sha256": market.expected_content_sha256,
                "action": "NO_TRADE",
                "reason": "No defensible edge",
            },
            base + timedelta(seconds=3),
        )
    pending = _finish_research(
        db, port, worker, work, "complete-pending", "pending-proposal", base + timedelta(seconds=2)
    )
    assert pending["status"] == "FAILED" and pending["error_code"] == "PROPOSAL_REQUIRED"

    # Both commands are queued in order, but completion was submitted before
    # the owner had persisted a decision for the proposal.
    with db.begin() as connection:
        port.submit(
            connection,
            "proposal.submit",
            "not-yet-decided-proposal",
            {
                "snapshot_id": str(market.snapshot_id),
                "snapshot_sha256": market.expected_content_sha256,
                "action": "NO_TRADE",
                "reason": "No defensible edge",
            },
            base + timedelta(milliseconds=3100),
        )
        port.submit(
            connection,
            "tasks.complete",
            "complete-before-decision",
            {
                "work_id": work["work_id"],
                "claim_request_id": work["claim_request_id"],
                "outcome": {"proposal_request_id": "not-yet-decided-proposal"},
            },
            base + timedelta(milliseconds=3200),
        )
        worker.process_pending(connection, now=base + timedelta(milliseconds=3300))
        early = port.task(connection, str(EntityId.deterministic("operator_task", "complete-before-decision")))
        assert early["status"] == "FAILED" and early["error_code"] == "PROPOSAL_REQUIRED"

    failed_worker = OperatorProcessor(snapshot_resolver=lambda _: None, constitution=worker.constitution)
    with db.begin() as connection:
        port.submit(
            connection,
            "proposal.submit",
            "failed-proposal",
            {
                "snapshot_id": str(market.snapshot_id),
                "snapshot_sha256": market.expected_content_sha256,
                "action": "NO_TRADE",
                "reason": "No defensible edge",
            },
            base + timedelta(seconds=4),
        )
        failed_worker.process_pending(connection, now=base + timedelta(seconds=4))
        assert (
            port.task(connection, str(EntityId.deterministic("operator_task", "failed-proposal")))["error_code"]
            == "SNAPSHOT_UNAVAILABLE"
        )
    failed = _finish_research(db, port, worker, work, "complete-failed", "failed-proposal", base + timedelta(seconds=5))
    assert failed["status"] == "FAILED" and failed["error_code"] == "PROPOSAL_REQUIRED"

    other = _other_instrument(market, "2607")
    other_worker = OperatorProcessor(snapshot_resolver=lambda _: other, constitution=worker.constitution)
    _submit_research_proposal(db, port, other_worker, other, "other-contract-proposal", base + timedelta(seconds=6))
    unrelated = _finish_research(
        db, port, worker, work, "complete-unrelated", "other-contract-proposal", base + timedelta(seconds=7)
    )
    assert unrelated["status"] == "FAILED" and unrelated["error_code"] == "PROPOSAL_REQUIRED"

    duplicate_work_id = EntityId.new("agent_work_task")
    with db.begin() as connection:
        connection.execute(
            text("""INSERT INTO fao.grok_operator_work
                (work_id,dedupe_key,kind,status,payload,due_at,expires_at,created_at,updated_at)
                VALUES (:id,'synthetic-second-research','RESEARCH_CONTEXT','PENDING',CAST(:payload AS jsonb),
                    :now,:expires,:now,:now)"""),
            {
                "id": duplicate_work_id.value,
                "payload": json.dumps(work["payload"]),
                "now": base + timedelta(seconds=7),
                "expires": base + timedelta(seconds=30),
            },
        )
        port.submit(
            connection,
            "tasks.claim",
            "claim-second-research",
            {"kind": "RESEARCH_CONTEXT"},
            base + timedelta(seconds=7),
        )
        worker.process_pending(connection, now=base + timedelta(seconds=7))
        second_work = port.task(connection, str(EntityId.deterministic("operator_task", "claim-second-research")))[
            "result"
        ]["work"]
        assert second_work["work_id"] == str(duplicate_work_id)

    _submit_research_proposal(db, port, worker, market, "valid-proposal", base + timedelta(seconds=8))
    with db.begin() as connection:
        # A different trading day cannot borrow the persisted decision.
        connection.execute(
            text(
                "UPDATE fao.grok_operator_work SET payload=jsonb_set(payload,'{trading_date}',to_jsonb(CAST(:day AS text))) WHERE work_id=:id"
            ),
            {
                "day": (market.trading_date_resolution.trading_date.value + timedelta(days=1)).isoformat(),
                "id": EntityId.parse(work["work_id"]).value,
            },
        )
    wrong_day = _finish_research(
        db, port, worker, work, "complete-wrong-day", "valid-proposal", base + timedelta(seconds=9)
    )
    assert wrong_day["status"] == "FAILED" and wrong_day["error_code"] == "PROPOSAL_REQUIRED"
    with db.begin() as connection:
        connection.execute(
            text(
                "UPDATE fao.grok_operator_work SET payload=jsonb_set(payload,'{trading_date}',to_jsonb(CAST(:day AS text))) WHERE work_id=:id"
            ),
            {"day": work["payload"]["trading_date"], "id": EntityId.parse(work["work_id"]).value},
        )
    accepted = _finish_research(
        db, port, worker, work, "complete-valid", "valid-proposal", base + timedelta(seconds=10)
    )
    assert accepted["status"] == "COMPLETED"
    reused = _finish_research(
        db, port, worker, second_work, "complete-reused", "valid-proposal", base + timedelta(seconds=11)
    )
    assert reused["status"] == "FAILED" and reused["error_code"] == "PROPOSAL_ALREADY_USED"
    with db.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM fao.grok_simulation_order")).scalar_one() == 0
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_operator_work WHERE work_id=:id"),
                {"id": EntityId.parse(work["work_id"]).value},
            ).scalar_one()
            == "COMPLETED"
        )


def test_research_completion_rejects_proposal_submitted_before_claim(db):
    market, port, worker, work = _claimed_research(db)
    base = market.as_of.value
    _submit_research_proposal(db, port, worker, market, "preclaim-proposal", base - timedelta(seconds=1))
    stale = _finish_research(
        db, port, worker, work, "complete-preclaim", "preclaim-proposal", base + timedelta(seconds=1)
    )
    assert stale["status"] == "FAILED" and stale["error_code"] == "PROPOSAL_REQUIRED"


def test_research_claim_uses_latest_unexpired_context_in_bucket(db):
    first = _market(at(13), at(14))
    later = first.as_of.value + timedelta(minutes=1)
    second = _market(at(13), type(first.as_of).from_datetime(later))
    worker = OperatorProcessor()
    port = OperatorPort()
    with db.begin() as connection:
        worker.publish_context(connection, first, first.as_of.value)
        worker.publish_context(connection, second, later)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_work")).scalar_one() == 1
        assert port.context(connection, instrument="SHFE.AG2606", now=later)["result"]["snapshot_id"] == str(
            second.snapshot_id
        )
        port.submit(connection, "tasks.claim", "claim-latest", {"kind": "RESEARCH_CONTEXT"}, later)
        worker.process_pending(connection, now=later)
        task = port.task(connection, str(EntityId.deterministic("operator_task", "claim-latest")))
        assert task["result"]["work"]["payload"]["snapshot_id"] == str(second.snapshot_id)


def test_fresh_context_reactivates_expired_work_in_same_bucket(db):
    first = _market(at(13), at(14))
    gap = first.as_of.value + timedelta(seconds=40)
    recovered_at = first.as_of.value + timedelta(minutes=1)
    recovered = _market(at(13), type(first.as_of).from_datetime(recovered_at))
    worker = OperatorProcessor()
    port = OperatorPort()
    with db.begin() as connection:
        worker.publish_context(connection, first, first.as_of.value)
        port.submit(connection, "tasks.claim", "claim-during-gap", {"kind": "RESEARCH_CONTEXT"}, gap)
        worker.process_pending(connection, now=gap)
        empty = port.task(connection, str(EntityId.deterministic("operator_task", "claim-during-gap")))
        assert empty["result"]["work"] is None
        worker.publish_context(connection, recovered, recovered_at)
        port.submit(connection, "tasks.claim", "claim-after-recovery", {"kind": "RESEARCH_CONTEXT"}, recovered_at)
        worker.process_pending(connection, now=recovered_at)
        task = port.task(connection, str(EntityId.deterministic("operator_task", "claim-after-recovery")))
        assert task["result"]["work"]["payload"]["snapshot_id"] == str(recovered.snapshot_id)
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_work")).scalar_one() == 1


def test_claim_rejects_legacy_long_lived_work_with_expired_payload(db):
    market = _market(at(13), at(14))
    later = market.as_of.value + timedelta(minutes=1)
    worker = OperatorProcessor()
    port = OperatorPort()
    with db.begin() as connection:
        worker.publish_context(connection, market, market.as_of.value)
        connection.execute(
            text("UPDATE fao.grok_operator_work SET expires_at=:legacy_expiry"),
            {"legacy_expiry": market.as_of.value + timedelta(hours=1)},
        )
        assert port.status(connection, now=later)["result"]["pending_research_work"] == 0
        port.submit(connection, "tasks.claim", "claim-legacy-stale", {"kind": "RESEARCH_CONTEXT"}, later)
        worker.process_pending(connection, now=later)
        task = port.task(connection, str(EntityId.deterministic("operator_task", "claim-legacy-stale")))
        assert task["result"]["work"] is None
        assert connection.execute(text("SELECT status FROM fao.grok_operator_work")).scalar_one() == "EXPIRED"


def test_expired_work_lease_is_reclaimed_without_duplicate_work(db):
    now = at(14).value
    port = OperatorPort()
    worker = OperatorProcessor()
    key = "review:lease-test"
    work = EntityId.deterministic("agent_work_task", key)
    with db.begin() as connection:
        connection.execute(
            text("""INSERT INTO fao.grok_operator_work
                (work_id,dedupe_key,kind,status,payload,due_at,created_at,updated_at)
                VALUES (:id,:key,'TRADE_REVIEW','PENDING','{}'::jsonb,:now,:now,:now)"""),
            {"id": work.value, "key": key, "now": now},
        )
        port.submit(connection, "tasks.claim", "first-lease", {}, now)
        worker.process_pending(connection, now=now)
        first = port.task(connection, str(EntityId.deterministic("operator_task", "first-lease")))
        work_id = first["result"]["work"]["work_id"]
    later = now + timedelta(minutes=11)
    with db.begin() as connection:
        port.submit(connection, "tasks.claim", "second-lease", {}, later)
        worker.process_pending(connection, now=later)
        second = port.task(connection, str(EntityId.deterministic("operator_task", "second-lease")))
        assert second["result"]["work"]["work_id"] == work_id
        port.submit(
            connection,
            "tasks.fail",
            "stale-owner",
            {"work_id": work_id, "claim_request_id": "first-lease", "outcome": {"summary": "obsolete"}},
            later,
        )
        worker.process_pending(connection, now=later)
        assert (
            connection.execute(
                text("SELECT error_code FROM fao.grok_operator_command WHERE request_id='stale-owner'")
            ).scalar_one()
            == "WORK_CLAIM_EXPIRED"
        )
        port.submit(
            connection,
            "tasks.fail",
            "current-owner",
            {"work_id": work_id, "claim_request_id": "second-lease", "outcome": {"summary": "reviewed"}},
            later,
        )
        worker.process_pending(connection, now=later)
        assert (
            connection.execute(
                text("SELECT status FROM fao.grok_operator_work WHERE work_id=:id"),
                {"id": EntityId.parse(work_id).value},
            ).scalar_one()
            == "FAILED"
        )
        assert connection.execute(text("SELECT count(*) FROM fao.grok_operator_work")).scalar_one() == 1
