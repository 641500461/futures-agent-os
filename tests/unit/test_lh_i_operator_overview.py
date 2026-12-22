from datetime import UTC, datetime

import pytest

from futures_agent_os.channel_gateway.lh_i_operator_overview import overview, summarize_calls, validate_config

ACCOUNT = "simulation_account_00000000-0000-7636-a58b-971d39e5c4f2"
CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id=ACCOUNT,
    decision_scope="main-lh-i-simulation",
    strategy_ref="grok-bot-discretionary-v1",
    instrument="DCE.LH2701",
    instruments=["DCE.LH2701", "DCE.I2701"],
    config_version="current",
    real_routing_enabled=False,
)
NOW = datetime(2026, 11, 12, tzinfo=UTC)


def test_failure_recovery_is_per_role_and_not_scientific_defer():
    calls = [
        dict(task_key="main_select", recorded_at=1, status="FAILED", failure_code="TransportClosedError"),
        dict(
            task_key="main_select",
            recorded_at=2,
            status="COMPLETED",
            failure_code=None,
            decision="DEFER",
            summary="缺样本",
        ),
    ]
    assert summarize_calls(calls)["current_failed_roles"] == []
    assert summarize_calls(calls)["recovered_roles"] == ["main_select"]
    calls += [dict(task_key="main_synthesize", recorded_at=3, status="FAILED", failure_code="ValueError")]
    assert summarize_calls(calls)["current_failed_roles"] == ["main_synthesize"]


@pytest.mark.parametrize(
    "change",
    [
        dict(account_id="other"),
        dict(decision_scope=""),
        dict(instruments=["DCE.I2701"]),
        dict(instruments=["DCE.LH2701", "DCE.LH2701"]),
        dict(real_routing_enabled=True),
        dict(schema_version="arch007-installed-runtime/1"),
    ],
)
def test_exact_install_binding_before_connect(change):
    with pytest.raises(ValueError, match="EXACT_INSTALLED_SIMULATION_CONFIG_REQUIRED"):
        overview(None, CONFIG | change)


class Result:
    def __init__(self, values):
        self.values = values

    def mappings(self):
        return iter(self.values)


class Connection:
    def __init__(self, fail=False, mismatch=False):
        self.calls = []
        self.fail = fail
        self.mismatch = mismatch

    def execution_options(self, **kw):
        assert kw == dict(isolation_level="REPEATABLE READ")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def begin(self):
        return self

    def execute(self, query, params=None):
        q = str(query)
        p = dict(params or {})
        self.calls.append((q, p))
        if self.fail and "lh-i:quotes" in q:
            raise RuntimeError("read failed")
        rows = []
        if "lh-i:context" in q:
            rows = [dict(cutoff=NOW, read_only="on", isolation="repeatable read")]
        elif "lh-i:binding" in q:
            rows = [
                dict(
                    producer_id="internal-main",
                    config_version="wrong" if self.mismatch else "current",
                    generation=3,
                    state="ACTIVE",
                    updated_at=NOW,
                )
            ]
        elif "lh-i:account" in q or "lh-i:strategy" in q:
            rows = [dict(present=1)]
        elif "lh-i:counts" in q:
            rows = [dict(lots_total=0, working_orders_total=0, fills_total=12)]
        elif "lh-i:model-calls" in q and p["instrument"] == "DCE.LH2701":
            rows = [
                dict(
                    task_key="main_select",
                    recorded_at=NOW,
                    status="COMPLETED",
                    failure_code=None,
                    decision="NO_TRADE",
                    summary="真实研究判断",
                    unknowns=["缺样本"],
                )
            ]
        elif "lh-i:artifacts" in q:
            rows = [dict(decision="DEFER", owner_reason="FULL_PLAN_PHASE_REQUIRED")]
        return Result(rows)


class Engine:
    def __init__(self, **kw):
        self.c = Connection(**kw)

    def connect(self):
        return self.c


def test_scoped_snapshot_single_instrument_and_short_circuit():
    e = Engine()
    result = overview(e, CONFIG)
    assert e.c.calls[0][0] == "SET TRANSACTION READ ONLY"
    assert result["最近在想什么"]["DCE.LH2701"]["model_records"][0]["summary"] == "真实研究判断"
    assert result["最近在想什么"]["DCE.I2701"]["call_health"]["state"] == "NO_MODEL_CALL_OBSERVED"
    assert result["最近在想什么"]["DCE.LH2701"]["call_health"]["state"] == "LATEST_ROLE_CALLS_COMPLETED"
    for q, p in e.c.calls:
        assert q.lstrip().startswith(("SELECT", "SET TRANSACTION READ ONLY", "SET LOCAL"))
        if "v3_autonomy_workflow_run" in q:
            for predicate in [
                "'decision_scope'=:scope",
                "'instrument')=:instrument",
                "'config_version'=:config",
                "'generation'=CAST(:generation AS text)",
            ]:
                assert predicate in q
        if "maint003_event_evidence" in q:
            assert "'account_id'=:typed" in q and "'decision_scope'=:scope" in q
    assert result["复盘后研究"]["DCE.LH2701"]["automatic_progress"] == "NOT_OBSERVED"
    assert "回放器" in result["复盘后研究"]["DCE.LH2701"]["解释"]


def test_db_failure_and_binding_mismatch_are_not_zero_success():
    with pytest.raises(RuntimeError, match="read failed"):
        overview(Engine(fail=True), CONFIG)
    e = Engine(mismatch=True)
    with pytest.raises(ValueError, match="EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED"):
        overview(e, CONFIG)
    assert not any("lh-i:quotes" in q for q, p in e.c.calls)


def test_validate_config():
    validate_config(CONFIG)


def test_compact_research_retains_real_labels_without_raw_manifest():
    from futures_agent_os.channel_gateway.lh_i_operator_overview import compact_event, compact_call

    event = dict(
        event_id="result:1",
        event_at=NOW,
        mode="LH_I_RESEARCH_COVERAGE_RESULT",
        artifact=dict(
            verdict="NEED_MORE_DATA",
            experiment_kind="RETAINED_EVENT_DATA_SUFFICIENCY",
            data_gaps=["REGISTERED_INTRADAY_COUNTERFACTUAL_REPLAYER_ABSENT"],
            tested_future_opportunities=0,
            strategy_backtest_completed=False,
            activation_allowed=False,
            source_manifest={"code": "irrelevant large manifest"},
        ),
    )
    output = compact_event(event)
    assert output["artifact"]["verdict"] == "NEED_MORE_DATA"
    assert output["artifact"]["tested_future_opportunities"] == 0
    assert output["artifact"]["strategy_backtest_completed"] is False
    assert "source_manifest" not in output["artifact"]
    call = compact_call(dict(summary="x" * 2000, unknowns=["y" * 1000] * 20, evidence_refs=["z"] * 20), detail=True)
    assert len(call["summary"]) == 650 and len(call["unknowns"]) == 4
    assert all(len(item) == 220 for item in call["unknowns"])
    assert len(call["evidence_refs"]) == 4


def test_configured_new_contract_is_the_only_market_and_workflow_scope():
    contract = "SHFE.CU2701"
    engine = Engine()
    out = overview(engine, CONFIG | {"instrument": contract, "instruments": [contract]})
    assert out["binding"]["instruments"] == [contract]
    assert set(out["最近在想什么"]) == {contract}
    scoped_queries = [(sql, args) for sql, args in engine.c.calls if ":instrument" in sql]
    assert scoped_queries
    assert all(args["instrument"] == contract for _, args in scoped_queries)
