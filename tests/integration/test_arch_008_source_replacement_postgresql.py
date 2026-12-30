"""Canonical inbox/audit in a disposable database; all quotes are synthetic."""

import os
from dataclasses import replace
from datetime import datetime, UTC, timedelta
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, text, Table, MetaData
from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor, OperatorError
from futures_agent_os.adapters.grok_simulation_runtime import SimulationRuntime
from futures_agent_os.adapters.tqsdk_use_admission import TqSourceUseGrant, TqUse
from futures_agent_os.accounting_settlement.persistent_simulation import PersistentSimulation
from futures_agent_os.decision.producer_fence import transition
from futures_agent_os.shared_kernel import EntityId, RecordedAt
from test_arch_004_plan_owner_postgresql import _authorities
from arch004_market_fixture import _market as base_market

URL = os.environ.get("FAO_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="dedicated disposable PostgreSQL required")
COMMAND = "market.resolve-source-replacement"


def _market(event, available, **kwargs):
    # Synthetic licensed-source identity only; never a provider/data assertion.
    from futures_agent_os.reference_market_data import MarketSnapshot

    x = base_market(event, available, **kwargs)
    observations = tuple(replace(o, source=replace(o.source, source_ref="tqsdk:quote:v1")) for o in x.observations)
    return MarketSnapshot.freeze(
        x.snapshot_id,
        x.as_of,
        x.trading_date_resolution,
        x.trading_calendar,
        observations,
        x.reference_resolutions,
        x.contract_rule_registry,
        x.rule_resolution,
        x.dataset_manifest,
        x.schema_version,
        x.quality_policy,
        x.intended_purpose,
        x.dynamic_price_limit_context,
    )


def seed_existing_precondition(c, case, exposure):
    # Only an isolated fixture precondition. This does not pretend a legacy
    # proposal was accepted as an internal complete plan.
    market = case["market"]
    rule = market.rule_resolution.rule
    now = market.as_of.value
    account = c.execute(text("select account_id from fao.grok_simulation_account")).scalar_one()
    order_id = EntityId.new("order").value
    row = dict(
        order_id=order_id,
        account_id=account,
        request_key="fixture-existing",
        request_sha256="a" * 64,
        plan_id=EntityId.new("trade_plan").value,
        plan_sha256="b" * 64,
        instrument=rule.instrument.reference_id,
        direction="LONG",
        quantity=1,
        filled_quantity=1 if exposure else 0,
        multiplier=rule.multiplier.amount,
        margin_ratio="0.1",
        fee_basis="PER_LOT",
        fee_value=0,
        close_fee_basis="PER_LOT",
        close_fee_value=0,
        stop_price="5900",
        risk_policy_ref="fixture",
        risk_policy_version=1,
        risk_policy_sha256="c" * 64,
        accepted_at=now,
        expires_at=now + timedelta(hours=1),
        status="FILLED" if exposure else "WORKING",
        rule_id=rule.rule_id.value,
        rule_version=rule.version,
        snapshot_sha256=market.expected_content_sha256,
        source_ref="ISOLATED_SYNTHETIC_EXISTING_PRECONDITION",
    )
    c.execute(Table("grok_simulation_order", MetaData(), schema="fao", autoload_with=c).insert(), row)
    if exposure:
        fill = EntityId.new("fill").value
        c.execute(
            Table("grok_simulation_fill", MetaData(), schema="fao", autoload_with=c).insert(),
            dict(
                fill_id=fill,
                order_id=order_id,
                snapshot_id=market.snapshot_id.value,
                instrument=rule.instrument.reference_id,
                direction="LONG",
                quantity=1,
                price="6001",
                fee=0,
                filled_at=now,
                rule_id=rule.rule_id.value,
                rule_version=rule.version,
                fill_model="ISOLATED_SYNTHETIC",
                source_ref="ISOLATED_SYNTHETIC_EXISTING_PRECONDITION",
            ),
        )
        c.execute(
            Table("grok_simulation_lot", MetaData(), schema="fao", autoload_with=c).insert(),
            dict(
                lot_id=EntityId.new("lot").value,
                account_id=account,
                source_fill_id=fill,
                instrument=rule.instrument.reference_id,
                direction="LONG",
                quantity=1,
                average_price="6001",
                multiplier=rule.multiplier.amount,
                margin=0,
                stop_price="5900",
                opened_at=now,
                trading_date=market.trading_date_resolution.trading_date.value,
            ),
        )


@pytest.fixture
def case():
    engine = create_engine(URL)
    with engine.begin() as c:
        assert c.execute(text("select current_database()")).scalar_one().startswith("fao_arch008_")
        c.execute(
            text(
                "TRUNCATE fao.grok_simulation_account,fao.grok_operator_command,fao.simulation_autonomy_mandate,fao.grok_simulation_service,fao.grok_simulation_outage,fao.grok_operator_control RESTART IDENTITY CASCADE"
            )
        )
        now = c.execute(text("select clock_timestamp()")).scalar_one()
    epoch = now - timedelta(seconds=8)
    market = _market(
        RecordedAt.from_datetime(now - timedelta(seconds=4)), RecordedAt.from_datetime(now - timedelta(seconds=3))
    )
    instrument = market.rule_resolution.rule.instrument.reference_id
    new = instrument.split(".")[0] + "." + instrument.split(".")[1].lower()
    account = EntityId.new("simulation_account")
    sim = PersistentSimulation()
    with engine.begin() as c:
        sim.initialize(c, account, market.as_of)
        c.execute(
            text(
                "INSERT INTO fao.grok_operator_control(singleton,paused,request_id,updated_at) VALUES(TRUE,true,'fixture',:now)"
            ),
            {"now": now},
        )
        sim.consume_snapshot(c, market, RecordedAt.from_datetime(now - timedelta(seconds=2)))
    _, mandate, binding, constitution, _, _, _ = _authorities(engine, market, account)
    with engine.begin() as c:
        c.execute(text("UPDATE fao.simulation_autonomy_mandate SET environment='sim_prod'"))
        transition(
            c,
            account_id=account.value,
            decision_scope="test",
            strategies=("strategy:test",),
            expected_generation=0,
            producer_id="internal-main",
            config_version="b" * 64,
            state="PAUSED_NEW_OPEN",
            evidence_ref="fixture",
        )
        c.execute(
            text(
                "INSERT INTO fao.grok_simulation_service(singleton,status,started_at,heartbeat_at,last_quote_at,updated_at) VALUES(TRUE,'RECOVERING',:epoch,:now,:now,:now)"
            ),
            {"epoch": epoch, "now": now},
        )
        outage = c.execute(
            text(
                "INSERT INTO fao.grok_simulation_outage(started_at,symbol,reason) VALUES(:started,'KQ.m@SHFE.ag','CAPTURE_UNAVAILABLE') RETURNING outage_id"
            ),
            {"started": epoch - timedelta(seconds=1)},
        ).scalar_one()
        other = c.execute(
            text(
                "INSERT INTO fao.grok_simulation_outage(started_at,symbol,reason) VALUES(:started,'KQ.m@SHFE.au','CAPTURE_UNAVAILABLE') RETURNING outage_id"
            ),
            {"started": epoch - timedelta(seconds=1)},
        ).scalar_one()
    cfg = {
        "account_id": str(account),
        "decision_scope": "test",
        "strategy_ref": "strategy:test",
        "instrument": instrument,
        "config_version": "b" * 64,
        "qualified_run_versions": [binding.run_versions_hash],
        "mandate_id": str(mandate.mandate_id.value),
        "mandate_version": 1,
        "binding_id": str(binding.binding_id.value),
        "binding_version": 1,
        "real_routing_enabled": False,
    }
    grant = TqSourceUseGrant(
        "tqsdk:quote:v1",
        frozenset({"SHFE.AG"}),
        frozenset({TqUse.SIMULATION_DECISION, TqUse.SIMULATION_EXECUTION, TqUse.LOCAL_RAW_RETENTION}),
        "fixture",
        "a" * 64,
        RecordedAt.from_datetime(epoch - timedelta(seconds=1)),
        RecordedAt.from_datetime(now + timedelta(hours=1)),
        False,
        "LOCAL_ONLY",
    )
    context = {
        "configured_symbols": (new, "KQ.m@SHFE.au"),
        "started_at": epoch,
        "snapshot": market,
        "installed_runtime": cfg,
        "grants": (grant,),
    }
    worker = OperatorProcessor(constitution=constitution, source_replacement_context_provider=lambda symbol: context)
    payload = {
        "expected_generation": 1,
        "expected_config_version": "b" * 64,
        "old_outage_id": outage,
        "old_symbol": "KQ.m@SHFE.ag",
        "expected_old_started_at": (epoch - timedelta(seconds=1)).isoformat(),
        "new_symbol": new,
        "evidence_ref": "fixture:reviewed-source-replacement",
    }
    yield {
        "engine": engine,
        "worker": worker,
        "context": context,
        "payload": payload,
        "market": market,
        "other": other,
        "epoch": epoch,
        "sim": sim,
    }
    engine.dispose()


def facts(engine):
    with engine.connect() as c:
        return {
            t: [dict(r) for r in c.execute(text("select * from fao." + t)).mappings()]
            for t in [
                "grok_simulation_account",
                "grok_simulation_order",
                "grok_simulation_fill",
                "grok_simulation_lot",
                "grok_simulation_ledger",
                "grok_operator_control",
                "grok_simulation_service",
                "autonomy_health_permit",
            ]
        }


def execute(case, request="source-replacement", payload=None):
    with case["engine"].begin() as c:
        OperatorPort().submit(c, COMMAND, request, payload or case["payload"])
    with case["engine"].begin() as c:
        case["worker"].process_pending(c)
    with case["engine"].connect() as c:
        return dict(
            c.execute(text("select * from fao.grok_operator_command where request_id=:id"), {"id": request})
            .mappings()
            .one()
        )


def test_canonical_replacement_audit_and_only_exact_outage_change(case):
    before = facts(case["engine"])
    result = execute(case)
    assert result["status"] == "COMPLETED", result
    assert result["result"]["resolution_kind"] == "SOURCE_REPLACEMENT"
    assert result["result"]["vendor_old_source_recovered"] is False
    assert result["result"]["new_symbol"] == case["payload"]["new_symbol"]
    assert facts(case["engine"]) == before
    with case["engine"].connect() as c:
        rows = list(c.execute(text("select * from fao.grok_simulation_outage order by outage_id")).mappings())
        assert (
            rows[0]["ended_at"] and rows[0]["symbol"] == "KQ.m@SHFE.ag" and rows[0]["reason"] == "CAPTURE_UNAVAILABLE"
        )
        assert rows[0]["recovered_snapshot_id"] == case["market"].snapshot_id.value
        assert rows[1]["ended_at"] is None
        assert c.execute(text("select count(*) from fao.grok_operator_task where status='COMPLETED'")).scalar_one() == 1
    assert execute(case)["result"] == result["result"]
    different = execute(case, "different-request")
    assert different["status"] == "FAILED"
    with pytest.raises(OperatorError, match="already used"):
        with case["engine"].begin() as c:
            OperatorPort().submit(c, COMMAND, "source-replacement", {**case["payload"], "evidence_ref": "other"})


@pytest.mark.parametrize(
    "change",
    [
        "unpaused",
        "fenced",
        "exposure",
        "working",
        "old_active",
        "new_absent",
        "config",
        "generation",
        "old_epoch",
        "service_epoch",
        "stale",
        "future",
        "unconsumed",
        "hash",
        "other_contract",
        "expired_grant",
        "expired_authority",
        "outage_id",
        "source_ref",
    ],
)
def test_replacement_rejects_without_business_or_other_outage_mutation(case, change):
    ctx = case["context"]
    p = case["payload"]
    engine = case["engine"]
    with engine.begin() as c:
        if change == "unpaused":
            c.execute(text("update fao.grok_operator_control set paused=false"))
        if change == "fenced":
            c.execute(
                text(
                    "update fao.grok_operator_control set stop_token='00000000-0000-7000-8000-000000000001',stop_requested_at=clock_timestamp()"
                )
            )
        if change == "old_active":
            ctx["configured_symbols"] += ("KQ.m@SHFE.ag",)
        if change == "new_absent":
            ctx["configured_symbols"] = ("KQ.m@SHFE.au",)
        if change == "config":
            p["expected_config_version"] = "c" * 64
        if change == "generation":
            p["expected_generation"] = 2
        if change == "old_epoch":
            ctx["started_at"] -= timedelta(hours=1)
        if change == "service_epoch":
            c.execute(text("update fao.grok_simulation_service set started_at=clock_timestamp()"))
        if change == "stale":
            c.execute(
                text("update fao.grok_simulation_market_event set processed_at=clock_timestamp()-interval '40 seconds'")
            )
        if change == "future":
            c.execute(
                text("update fao.grok_simulation_market_event set available_time=clock_timestamp()+interval '1 minute'")
            )
        if change == "unconsumed":
            c.execute(text("update fao.grok_simulation_market_event set status='SKIPPED_STALE'"))
        if change == "hash":
            c.execute(text("update fao.grok_simulation_market_event set snapshot_sha256=:sha"), {"sha": "f" * 64})
        if change == "other_contract":
            p["new_symbol"] = "SHFE.ag9999"
            ctx["configured_symbols"] += ("SHFE.ag9999",)
        if change == "expired_grant":
            ctx["grants"] = (
                replace(
                    ctx["grants"][0], effective_until=RecordedAt.from_datetime(datetime.now(UTC) - timedelta(seconds=1))
                ),
            )
        if change == "expired_authority":
            c.execute(
                text("update fao.simulation_autonomy_mandate set expires_at=clock_timestamp()-interval '1 second'")
            )
        if change == "outage_id":
            p["old_outage_id"] = case["other"]
        if change == "source_ref":
            c.execute(text("update fao.grok_simulation_market_event set source_ref='other:vendor'"))
        if change in ["exposure", "working"]:
            seed_existing_precondition(c, case, change == "exposure")
    before = facts(engine)
    result = execute(case)
    assert result["status"] == "FAILED", (change, result)
    assert facts(engine) == before
    with engine.connect() as c:
        assert (
            c.execute(text("select count(*) from fao.grok_simulation_outage where ended_at is not null")).scalar_one()
            == 0
        )


def test_failed_transaction_rolls_back_closure_and_audit_then_recovery_reuses_only_committed_source(case):
    engine = case["engine"]
    with engine.begin() as c:
        OperatorPort().submit(c, COMMAND, "rollback", case["payload"])
    with pytest.raises(RuntimeError):
        with engine.begin() as c:
            case["worker"].process_pending(c)
            raise RuntimeError("synthetic-crash-before-commit")
    with engine.connect() as c:
        assert (
            c.execute(text("select status from fao.grok_operator_command where request_id='rollback'")).scalar_one()
            == "PENDING"
        )
        assert (
            c.execute(text("select count(*) from fao.grok_simulation_outage where ended_at is not null")).scalar_one()
            == 0
        )
    with engine.begin() as c:
        case["worker"].process_pending(c)
    with engine.connect() as c:
        assert (
            c.execute(text("select status from fao.grok_operator_command where request_id='rollback'")).scalar_one()
            == "COMPLETED"
        )


def test_real_owner_quote_path_and_command_serialize_without_deadlock(case):
    engine = case["engine"]
    before = facts(engine)
    with engine.begin() as c:
        OperatorPort().submit(c, COMMAND, "race", case["payload"])

    def command():
        with engine.begin() as c:
            case["worker"].process_pending(c)

    def quote():
        now = datetime.now(UTC)
        market = _market(
            RecordedAt.from_datetime(now - timedelta(milliseconds=200)),
            RecordedAt.from_datetime(now - timedelta(milliseconds=100)),
            same_rule_as=case["market"],
        )
        with engine.begin() as c:
            c.execute(text("set local lock_timeout='3s'"))
            case["sim"].consume_snapshot(c, market, RecordedAt.from_datetime(now))
            SimulationRuntime._recovered_quote(c, market, RecordedAt.from_datetime(now), case["payload"]["new_symbol"])

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(command), pool.submit(quote)]
        for f in futures:
            f.result(timeout=8)
    with engine.connect() as c:
        assert (
            c.execute(text("select status from fao.grok_operator_command where request_id='race'")).scalar_one()
            == "COMPLETED"
        )
        assert (
            c.execute(text("select status from fao.grok_simulation_service")).scalar_one() == "RECOVERING"
        )  # unrelated AU outage preserved
    after = facts(engine)
    for t in [
        "grok_simulation_account",
        "grok_simulation_order",
        "grok_simulation_fill",
        "grok_simulation_lot",
        "grok_simulation_ledger",
        "grok_operator_control",
        "autonomy_health_permit",
    ]:
        assert before[t] == after[t]


@pytest.mark.parametrize("rollback", [False, True])
def test_current_runtime_alias_callback_uses_only_actual_committed_consumption(case, monkeypatch, rollback):
    class Capture:
        configured = (case["payload"]["new_symbol"],)
        failed_symbols = ()
        snapshot_symbols = {}

        def __call__(self):
            now = datetime.now(UTC)
            self.market = _market(
                RecordedAt.from_datetime(now - timedelta(milliseconds=1)),
                RecordedAt.from_datetime(now),
                same_rule_as=case["market"],
            )
            self.snapshot_symbols = {self.market.snapshot_id.value: case["payload"]["new_symbol"]}
            return (self.market,)

    capture = Capture()
    runtime = SimulationRuntime(case["engine"], capture=capture)
    assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] is None
    if rollback:
        original = runtime.simulation.consume_snapshot

        def fail(c, s, n):
            original(c, s, n)
            raise RuntimeError("synthetic-consume-rollback")

        monkeypatch.setattr(runtime.simulation, "consume_snapshot", fail)
        with pytest.raises(RuntimeError):
            runtime.run(max_cycles=1)
        assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] is None
    else:
        runtime.run(max_cycles=1)
        context = runtime.source_replacement_context(case["payload"]["new_symbol"])
        assert context["snapshot"] == capture.market
        with case["engine"].connect() as c:
            assert (
                context["started_at"]
                == c.execute(text("select started_at from fao.grok_simulation_service")).scalar_one()
            )
            assert (
                c.execute(
                    text("select status from fao.grok_simulation_market_event where snapshot_id=:id"),
                    {"id": capture.market.snapshot_id.value},
                ).scalar_one()
                == "CONSUMED"
            )
        runtime.capture_symbol_failed("KQ.m@SHFE.au")
        assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] == capture.market
        runtime.capture_symbol_failed(case["payload"]["new_symbol"])
        capture.failed_symbols = (case["payload"]["new_symbol"],)
        assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] is None
        capture.failed_symbols = ()  # next batch resets flags before on_poll
        assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] is None
        runtime.run(max_cycles=1)
        assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] == capture.market


@pytest.mark.parametrize("failure", ["exception", "empty", "rejected"])
def test_known_failed_batch_revokes_prior_committed_provenance_until_new_success(case, failure):
    from futures_agent_os.reference_market_data import MarketSnapshot, SnapshotPurpose

    class Capture:
        configured = (case["payload"]["new_symbol"],)
        failed_symbols = ()
        snapshot_symbols = {}
        count = 0

        def __call__(self):
            self.count += 1
            if self.count == 2:
                if failure == "exception":
                    raise RuntimeError("synthetic-provider-failure")
                if failure == "empty":
                    return ()
                x = self.first
                rejected = MarketSnapshot.freeze(
                    EntityId.new("market_snapshot"),
                    x.as_of,
                    x.trading_date_resolution,
                    x.trading_calendar,
                    x.observations,
                    x.reference_resolutions,
                    x.contract_rule_registry,
                    x.rule_resolution,
                    x.dataset_manifest,
                    x.schema_version,
                    x.quality_policy,
                    SnapshotPurpose.DISPLAY,
                    x.dynamic_price_limit_context,
                )
                return (rejected,)
            now = datetime.now(UTC)
            self.first = _market(
                RecordedAt.from_datetime(now - timedelta(milliseconds=1)),
                RecordedAt.from_datetime(now),
                same_rule_as=case["market"],
            )
            self.snapshot_symbols = {self.first.snapshot_id.value: case["payload"]["new_symbol"]}
            return (self.first,)

    capture = Capture()
    runtime = SimulationRuntime(case["engine"], capture=capture, sleep=lambda _: None)
    runtime.run(max_cycles=2)
    assert runtime.source_replacement_context(case["payload"]["new_symbol"])["snapshot"] is None
