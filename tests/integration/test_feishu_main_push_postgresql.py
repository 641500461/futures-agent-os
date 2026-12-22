"""Exact committed-source joins on an explicitly disposable PostgreSQL DB."""

import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.feishu_main_push import (
    committed_sources,
    latest_completed_main_sources,
    lookup_committed_source,
)

URL = os.environ.get("FAO_FEISHU_PUSH_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    "/fao_arch008_feishu_push_test?" not in URL, reason="requires dedicated disposable Feishu push source database"
)
ACCOUNT = "00000000-0000-7636-a58b-971d39e5c4f2"
CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id="simulation_account_" + ACCOUNT,
    decision_scope="main-scope",
    strategy_ref="same-strategy",
    instrument="DCE.LH2701",
    instruments=["DCE.LH2701", "DCE.I2701"],
    config_version="current",
    real_routing_enabled=False,
)


def test_exact_plan_scope_and_claimed_plan_entry_and_exit_facts():
    engine = create_engine(URL)
    try:
        with engine.begin() as c:
            assert c.execute(text("SELECT to_regclass('fao.arch_producer_binding')")).scalar_one() is None
            for schema in ("fao", "agent_shadow", "agent_checkpoint"):
                c.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema}"))
            ddl = {
                "fao.arch_producer_binding": "account_id uuid,decision_scope text,producer_id text,config_version text,generation int,state text,updated_at timestamptz",
                "fao.arch_producer_strategy": "account_id uuid,decision_scope text,strategy_ref text",
                "fao.grok_simulation_account": "account_id uuid,config_sha256 text,updated_at timestamptz",
                "agent_checkpoint.v3_autonomy_workflow_run": "run_id uuid,trigger_payload jsonb",
                "agent_shadow.expert_trace": "run_id uuid,task_key text,recorded_at timestamptz,content jsonb",
                "fao.arch_trade_intent": "request_key text,recorded_at timestamptz,outcome text,reason text,order_id uuid,requested jsonb,resolved jsonb",
                "fao.grok_simulation_order": "order_id uuid,account_id uuid,plan_id uuid,instrument text,direction text,quantity numeric,filled_quantity numeric,status text,accepted_at timestamptz,cancel_reason text,stop_price numeric,take_profit_price numeric,time_limit_at timestamptz,source_ref text,producer_claim jsonb",
                "fao.grok_simulation_fill": "fill_id uuid,order_id uuid,instrument text,direction text,quantity numeric,price numeric,fee numeric,filled_at timestamptz",
                "fao.grok_simulation_ledger": "entry_id uuid,fill_id uuid,entry_type text,amount numeric,account_id uuid",
                "fao.grok_simulation_lot": "lot_id uuid,source_fill_id uuid,account_id uuid,instrument text,quantity numeric,stop_price numeric,position_version int,exit_target_quantity numeric,opened_at timestamptz",
                "fao.grok_operator_control": "singleton bool,paused bool,stop_token text",
                "fao.grok_simulation_service": "singleton bool,status text",
            }
            for table, columns in ddl.items():
                c.execute(text(f"CREATE TABLE {table} ({columns})"))
            c.execute(
                text(
                    "INSERT INTO fao.arch_producer_binding VALUES(:a,'main-scope','internal-main','current',9,'ACTIVE',now())"
                ),
                {"a": ACCOUNT},
            )
            c.execute(
                text("INSERT INTO fao.arch_producer_strategy VALUES(:a,'main-scope','same-strategy')"), {"a": ACCOUNT}
            )
            c.execute(text("INSERT INTO fao.grok_simulation_account VALUES(:a,'risk-config',now())"), {"a": ACCOUNT})
            correct_run = None
            for scope, instrument, claim_present in (
                ("main-scope", "DCE.LH2701", True),
                ("other-scope", "DCE.LH2701", True),
                ("main-scope", "DCE.I2701", True),
                ("main-scope", "DCE.LH2701", False),
            ):
                run = uuid4()
                correct_run = correct_run or run
                trigger = dict(account_id="simulation_account_" + ACCOUNT, decision_scope=scope, instrument=instrument)
                c.execute(
                    text("INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:run,CAST(:payload AS jsonb))"),
                    dict(run=run, payload=json.dumps(trigger)),
                )
                if claim_present:
                    claim = dict(
                        producer_id="internal-main",
                        account_id=ACCOUNT,
                        decision_scope=scope,
                        generation=2,
                        config_version="previous",
                    )
                    c.execute(
                        text(
                            "INSERT INTO agent_shadow.expert_trace VALUES(:run,'arch007:producer-claim',now(),CAST(:content AS jsonb))"
                        ),
                        dict(run=run, content=json.dumps(dict(producer_claim=claim))),
                    )
                c.execute(
                    text(
                        "INSERT INTO agent_shadow.expert_trace VALUES(:run,'main_synthesize',now(),CAST(:content AS jsonb))"
                    ),
                    dict(
                        run=run,
                        content=json.dumps(
                            dict(
                                implementation_kind="LLM_PROVIDER",
                                status="COMPLETED",
                                output=dict(decision="NO_TRADE", summary="historical fact"),
                            )
                        ),
                    ),
                )
                # Every plan deliberately has identical account/strategy/contract.
                # The mismatched I workflow must not lend scope to an LH plan.
                plan = dict(
                    account_id="simulation_account_" + ACCOUNT, strategy_ref="same-strategy", instrument="DCE.LH2701"
                )
                c.execute(
                    text(
                        "INSERT INTO fao.arch_trade_intent VALUES(:key,now(),'DEFER','reason',NULL,CAST(:requested AS jsonb),NULL)"
                    ),
                    dict(key="arch007:" + str(run), requested=json.dumps(dict(plan=plan))),
                )
            c.execute(
                text(
                    "INSERT INTO fao.arch_trade_intent VALUES('unbound-key',now(),'DEFER','reason',NULL,CAST(:requested AS jsonb),NULL)"
                ),
                dict(requested=json.dumps(dict(plan=plan))),
            )
            eligible_order_ids = []
            entry_plan = uuid4()
            for scope, protective in (("main-scope", False), ("main-scope", True), ("other-scope", False)):
                order_id, plan_id = uuid4(), uuid4()
                if scope == "main-scope":
                    plan_id = entry_plan
                claim = (
                    None if protective else dict(producer_id="internal-main", account_id=ACCOUNT, decision_scope=scope)
                )
                c.execute(
                    text("""INSERT INTO fao.grok_simulation_order
                    (order_id,account_id,plan_id,instrument,direction,quantity,filled_quantity,status,accepted_at,source_ref,producer_claim)
                    VALUES(:id,:a,:plan,'DCE.LH2701','LONG',1,1,'FILLED',now(),:source,CAST(:claim AS jsonb))"""),
                    dict(
                        id=order_id,
                        a=ACCOUNT,
                        plan=plan_id,
                        source="local-simulation:protection" if protective else "main",
                        claim=json.dumps(claim),
                    ),
                )
                c.execute(
                    text("INSERT INTO fao.grok_simulation_fill VALUES(:fill,:order,'DCE.LH2701','LONG',1,100,2,now())"),
                    dict(fill=uuid4(), order=order_id),
                )
                if scope == "main-scope":
                    eligible_order_ids.append(str(order_id))
        items = committed_sources(engine, CONFIG)
        known = tuple(item["source_ref"] for item in items if item["kind"] == "MODEL_CALL")
        assert len(known) == 2
        assert not any(
            item["kind"] == "MODEL_CALL" for item in committed_sources(engine, CONFIG, known_model_call_refs=known)
        )
        # Committed after the poll but carrying an older source timestamp:
        # an exact unseen identity is still fetched.
        with engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO agent_shadow.expert_trace VALUES(:run,'post_trade_main','2020-01-01T00:00:00Z',CAST(:content AS jsonb))"
                ),
                dict(
                    run=correct_run,
                    content=json.dumps(
                        dict(
                            implementation_kind="LLM_PROVIDER",
                            status="COMPLETED",
                            output=dict(decision="TRADE", summary="late old committed fact"),
                        )
                    ),
                ),
            )
        unseen = [
            item
            for item in committed_sources(engine, CONFIG, known_model_call_refs=known)
            if item["kind"] == "MODEL_CALL"
        ]
        assert [item["source_ref"] for item in unseen] == ["main-call:" + str(correct_run) + ":post_trade_main"]
        exact_ref = "main-call:" + str(correct_run) + ":post_trade_main"
        assert lookup_committed_source(engine, CONFIG, exact_ref)["source_ref"] == exact_ref
        assert not any(
            item["kind"] == "MODEL_CALL"
            for item in committed_sources(engine, CONFIG, model_call_ref="arch-intent:arch007:" + str(correct_run))
        )
        assert (
            lookup_committed_source(engine, CONFIG, "arch-intent:arch007:" + str(correct_run))["kind"]
            == "PLAN_RESOLUTION"
        )
        latest = latest_completed_main_sources(engine, CONFIG, candidate_limit=1)
        assert {item["instrument"] for item in latest} == set(CONFIG["instruments"])
        assert all(item["facts"]["task_key"] == "main_synthesize" for item in latest)
        plans = [item for item in items if item["kind"] == "PLAN_RESOLUTION"]
        assert [item["source_ref"] for item in plans] == ["arch-intent:arch007:" + str(correct_run)]
        orders = [item for item in items if item["kind"] == "ORDER"]
        fills = [item for item in items if item["kind"] == "FILL"]
        assert {item["facts"]["order_id"] for item in orders} == set(eligible_order_ids)
        assert {item["facts"]["order_id"] for item in fills} == set(eligible_order_ids)
    finally:
        engine.dispose()
