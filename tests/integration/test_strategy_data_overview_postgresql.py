"""Read projection against a disposable empty SQL database, never production."""

import json
import os
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

MODULE = Path(__file__).resolve().parents[2] / "src/futures_agent_os/channel_gateway/lh_i_operator_overview.py"
spec = importlib.util.spec_from_file_location("strategy_data_sql_candidate", MODULE)
projection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(projection)
overview = projection.overview

URL = os.environ.get("FAO_LH_I_OVERVIEW_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    "arch008_bot_overview_test" not in URL, reason="requires dedicated disposable overview database"
)
ACCOUNT = "simulation_account_00000000-0000-7636-a58b-971d39e5c4f2"
SCOPE = "main-lh-i-simulation"
CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id=ACCOUNT,
    decision_scope=SCOPE,
    strategy_ref="grok-bot-discretionary-v1",
    instrument="DCE.LH2701",
    instruments=["DCE.LH2701", "DCE.I2701"],
    config_version="test-config",
    real_routing_enabled=False,
)


def test_real_opportunity_scan_projects_assessment_and_never_reuses_older_workflow():
    engine = create_engine(URL)
    with engine.begin() as c:
        # Refuse existing tables rather than clearing any preexisting state.
        assert c.execute(text("SELECT to_regclass('fao.arch_producer_binding')")).scalar_one() is None
        for schema in ("fao", "agent_shadow", "agent_checkpoint"):
            c.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
        ddl = {
            "fao.arch_producer_binding": "account_id uuid,decision_scope text,producer_id text,config_version text,generation int,state text,updated_at timestamptz",
            "fao.arch_producer_strategy": "account_id uuid,decision_scope text,strategy_ref text",
            "fao.grok_simulation_account": "account_id uuid",
            "fao.grok_simulation_service": "singleton bool,status text,started_at timestamptz,heartbeat_at timestamptz,last_quote_at timestamptz",
            "fao.grok_operator_control": "singleton bool,paused bool,stop_token text,updated_at timestamptz",
            "fao.grok_simulation_market_event": "snapshot_id text,instrument text,event_time timestamptz,processed_at timestamptz,status text",
            "agent_checkpoint.v3_autonomy_workflow_run": "run_id uuid,trigger_payload jsonb,run_status text,current_stage text,created_at timestamptz,updated_at timestamptz",
            "agent_shadow.expert_trace": "run_id uuid,task_key text,recorded_at timestamptz,content_sha256 text,content jsonb",
            "agent_shadow.artifact": "run_id uuid,kind text,recorded_at timestamptz,content_sha256 text,content jsonb",
            "fao.grok_simulation_lot": "account_id uuid,instrument text,direction text,quantity numeric,opened_at timestamptz",
            "fao.grok_simulation_order": "account_id uuid,order_id uuid,instrument text,direction text,quantity numeric,filled_quantity numeric,status text,accepted_at timestamptz",
            "fao.grok_simulation_fill": "fill_id uuid,order_id uuid,instrument text,direction text,quantity numeric,filled_at timestamptz",
            "fao.grok_simulation_ledger": "account_id uuid,fill_id uuid,entry_type text,amount numeric",
            "fao.maint003_event_evidence": "event_id text,event_at timestamptz,actual_contract text,payload jsonb",
            "agent_checkpoint.research_refresh_job": "scope jsonb,state text",
        }
        for table, columns in ddl.items():
            c.execute(text(f"CREATE TABLE {table} ({columns})"))
        account = ACCOUNT.removeprefix("simulation_account_")
        c.execute(
            text("INSERT INTO fao.arch_producer_binding VALUES(:a,:s,'internal-main','test-config',3,'ACTIVE',now())"),
            dict(a=account, s=SCOPE),
        )
        c.execute(
            text("INSERT INTO fao.arch_producer_strategy VALUES(:a,:s,:r)"),
            dict(a=account, s=SCOPE, r=CONFIG["strategy_ref"]),
        )
        c.execute(text("INSERT INTO fao.grok_simulation_account VALUES(:a)"), dict(a=account))
        for index, (scope, instrument, generation, summary) in enumerate(
            [
                (SCOPE, "DCE.LH2701", 3, "actual scientific judgment"),
                ("other-scope", "DCE.LH2701", 3, "scope pollution"),
                (SCOPE, "SHFE.AG2612", 3, "silver pollution"),
                (SCOPE, "DCE.LH2701", 2, "generation pollution"),
                (SCOPE, "DCE.LH2701", 3, "config pollution"),
                (SCOPE, "DCE.LH2701", 3, "account pollution"),
            ]
        ):
            run = uuid4()
            payload = dict(
                account_id=ACCOUNT if index != 5 else "other-account", decision_scope=scope, instrument=instrument
            )
            c.execute(
                text(
                    "INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:r,CAST(:p AS jsonb),'DEFERRED','OPPORTUNITY_SCAN',now()+:i*interval '1 second',now())"
                ),
                dict(r=run, p=json.dumps(payload), i=index),
            )
            for task, content in [
                (
                    "arch007:producer-claim",
                    dict(
                        producer_claim=dict(
                            account_id=account if index != 5 else "other-account",
                            producer_id="internal-main",
                            decision_scope=scope,
                            config_version="wrong" if index == 4 else "test-config",
                            generation=generation,
                        )
                    ),
                ),
                (
                    "main_select",
                    dict(
                        implementation_kind="LLM_PROVIDER",
                        status="COMPLETED",
                        output=dict(decision="DEFER", summary=summary, unknowns=["input data gap"]),
                    ),
                ),
            ]:
                c.execute(
                    text("INSERT INTO agent_shadow.expert_trace VALUES(:r,:t,now(),:h,CAST(:p AS jsonb))"),
                    dict(r=run, t=task, h="fixture", p=json.dumps(content)),
                )
            if index == 0:
                correct_run = run
                binding = dict(
                    strategy_ref=CONFIG["strategy_ref"],
                    strategy_version="quote-v1",
                    scope=dict(instrument=instrument, decision_scope=SCOPE),
                )
                assessment = dict(
                    version="arch008-strategy-data/1",
                    binding=binding,
                    status="DATA_SUFFICIENT",
                    gaps=[],
                    required_roles=["strategy", "pre_trade_critic", "portfolio", "risk_analyst"],
                    contract_sha256="contract-fixture",
                    qualification_ref="review-fixture",
                )
                candidate = dict(
                    decision="DEFER",
                    internal_runtime=dict(reason="FULL_PLAN_PHASE_REQUIRED"),
                    strategy_data_assessment=assessment,
                    strategy_data_assessments=[assessment],
                    background_research_outcome={
                        "research": dict(
                            status="FAILED",
                            reason="PROVIDER_FAILED",
                            decision=None,
                            summary="background only",
                            binding=binding,
                            gating=False,
                        )
                    },
                )
                c.execute(
                    text(
                        "INSERT INTO agent_shadow.artifact VALUES(:r,'OPPORTUNITY_SCAN',now(),'fixture',CAST(:p AS jsonb))"
                    ),
                    dict(
                        r=run,
                        p=json.dumps({**candidate, "research_result": candidate}),
                    ),
                )
        c.execute(
            text(
                "INSERT INTO agent_shadow.expert_trace SELECT run_id,'market_regime',now(),'failure-fixture',CAST(:p AS jsonb) FROM agent_shadow.expert_trace WHERE task_key='main_select' AND content->'output'->>'summary'='actual scientific judgment'"
            ),
            dict(
                p=json.dumps(
                    dict(implementation_kind="LLM_PROVIDER", status="FAILED", failure_code="TransportClosedError")
                )
            ),
        )
        for tag, event_account, event_scope, event_instrument in [
            ("actual", ACCOUNT, SCOPE, "DCE.LH2701"),
            ("other-account", "other-account", SCOPE, "DCE.LH2701"),
            ("other-scope", ACCOUNT, "other-scope", "DCE.LH2701"),
            ("other-contract", ACCOUNT, SCOPE, "SHFE.AG2612"),
        ]:
            artifact = dict(
                account_id=event_account,
                decision_scope=event_scope,
                instrument=event_instrument,
                verdict="NEED_MORE_DATA",
                tested_future_opportunities=0,
                strategy_backtest_completed=False,
                data_gaps=["REGISTERED_INTRADAY_COUNTERFACTUAL_REPLAYER_ABSENT"],
            )
            c.execute(
                text("INSERT INTO fao.maint003_event_evidence VALUES(:id,now(),:instrument,CAST(:payload AS jsonb))"),
                dict(
                    id=tag,
                    instrument=event_instrument,
                    payload=json.dumps(dict(mode="LH_I_RESEARCH_COVERAGE_RESULT", artifact=artifact)),
                ),
            )
    result = overview(engine, CONFIG)
    lh = result["最近在想什么"]["DCE.LH2701"]
    assert [item.get("summary") for item in lh["model_records"] if item.get("summary")] == [
        "actual scientific judgment"
    ]
    assert lh["latest_successful_main"][0]["summary"] == "actual scientific judgment"
    assert lh["latest_workflow_artifacts"][0]["owner_reason"] == "FULL_PLAN_PHASE_REQUIRED"
    assert result["最近在想什么"]["DCE.I2701"]["call_health"]["state"] == "NO_MODEL_CALL_OBSERVED"
    assert result["snapshot"]["read_only"] == "on"
    assert result["snapshot"]["isolation"] == "repeatable read"

    assert lh["call_health"]["current_failed_roles"] == ["market_regime"]
    assert [event["event_id"] for event in result["复盘后研究"]["DCE.LH2701"]["events"]] == ["actual"]
    assert result["复盘后研究"]["DCE.LH2701"]["events"][0]["artifact"]["tested_future_opportunities"] == 0
    data = result["operator_summary"]["DCE.LH2701"]["strategy_data"]
    assert data["state"] == "OBSERVED_DETERMINISTIC_STRATEGY_DATA_ASSESSMENT"
    assert data["run_id"] == str(correct_run)
    assert data["selected_contract"]["status"] == "DATA_SUFFICIENT"
    assert data["selected_contract"]["binding"] == binding
    assert data["contracts"][0]["gaps"] == []
    assert data["background_research"]["research"]["reason"] == "PROVIDER_FAILED"
    assert data["background_research"]["research"]["gating"] is False
    # A newer exact account/config/generation workflow without an assessment must
    # stay unobserved. Older successful artifacts must not be used as current.
    new_run = uuid4()
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:r,CAST(:p AS jsonb),'DEFERRED','OPPORTUNITY_SCAN',now()+interval '1 hour',now())"
            ),
            dict(r=new_run, p=json.dumps(dict(account_id=ACCOUNT, decision_scope=SCOPE, instrument="DCE.LH2701"))),
        )
        c.execute(
            text(
                "INSERT INTO agent_shadow.expert_trace VALUES(:r,'arch007:producer-claim',now(),'new-claim',CAST(:p AS jsonb))"
            ),
            dict(
                r=new_run,
                p=json.dumps(
                    dict(
                        producer_claim=dict(
                            account_id=account,
                            decision_scope=SCOPE,
                            producer_id="internal-main",
                            config_version="test-config",
                            generation=3,
                        )
                    )
                ),
            ),
        )
    missing = overview(engine, CONFIG)["operator_summary"]["DCE.LH2701"]["strategy_data"]
    assert missing["state"] == "NOT_OBSERVED_FOR_LATEST_WORKFLOW" and missing["selected_contract"] is None
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO agent_shadow.artifact VALUES(:r,'OPPORTUNITY_SCAN',now(),'new-no-assessment',CAST(:p AS jsonb))"
            ),
            dict(r=new_run, p=json.dumps(dict(decision="DEFER"))),
        )
    missing = overview(engine, CONFIG)["operator_summary"]["DCE.LH2701"]["strategy_data"]
    assert missing["state"] == "NOT_OBSERVED_FOR_LATEST_WORKFLOW" and missing["contracts"] == []
    engine.dispose()
