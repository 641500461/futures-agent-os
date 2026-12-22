"""Exact source/producer filtering against an explicitly disposable empty DB."""

import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.main_on_demand import InstalledMainResearchAdapter

URL = os.environ.get("FAO_MAIN_RESEARCH_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    "fao_arch008_main_research_test_" not in URL, reason="requires dedicated disposable Main research database"
)


def test_actual_readonly_snapshot_excludes_other_generation_and_scopes():
    engine = create_engine(URL)
    account = str(uuid4())
    config = dict(
        schema_version="arch007-installed-runtime/2",
        real_routing_enabled=False,
        account_id=f"simulation_account_{account}",
        decision_scope="test-main",
        strategy_ref="test-strategy",
        instrument="DCE.LH2701",
        instruments=["DCE.LH2701", "DCE.I2701"],
        config_version="installed",
        expert_registry="/fixture/not-read-by-this-source-test",
    )
    with engine.begin() as c:
        assert c.execute(text("SELECT to_regclass('fao.arch_producer_binding')")).scalar_one() is None
        for schema in ("fao", "agent_shadow", "agent_checkpoint"):
            c.execute(text(f"CREATE SCHEMA {schema}"))
        definitions = {
            "fao.arch_producer_binding": "account_id uuid,decision_scope text,producer_id text,config_version text,generation int,state text",
            "fao.grok_simulation_account": "account_id uuid,cash numeric,realized_pnl numeric,fees numeric,updated_at timestamptz",
            "fao.arch_producer_strategy": "account_id uuid,decision_scope text,strategy_ref text",
            "fao.grok_operator_control": "singleton bool,paused bool,stop_token text",
            "fao.grok_simulation_lot": "account_id uuid,instrument text",
            "fao.grok_simulation_order": "account_id uuid,instrument text,status text",
            "agent_shadow.expert_trace": "run_id uuid,task_key text,recorded_at timestamptz,content_sha256 text,content jsonb",
            "agent_checkpoint.v3_autonomy_workflow_run": "run_id uuid,trigger_payload jsonb",
        }
        for table, definition in definitions.items():
            c.execute(text(f"CREATE TABLE {table}({definition})"))
        c.execute(
            text(
                "INSERT INTO fao.arch_producer_binding VALUES(:a,'test-main','internal-main','installed',11,'ACTIVE')"
            ),
            {"a": account},
        )
        c.execute(text("INSERT INTO fao.grok_simulation_account VALUES(:a,100000,0,0,now())"), {"a": account})
        c.execute(text("INSERT INTO fao.arch_producer_strategy VALUES(:a,'test-main','test-strategy')"), {"a": account})
        c.execute(text("INSERT INTO fao.grok_operator_control VALUES(true,false,'secret-never-returned')"))
        c.execute(text("INSERT INTO fao.grok_simulation_lot VALUES(:a,'DCE.I2701')"), {"a": account})
        c.execute(text("INSERT INTO fao.grok_simulation_order VALUES(:a,'DCE.I2701','FILLED')"), {"a": account})
        correct_run = None
        fallback_run = None
        for index, (scope, generation, version, symbol) in enumerate(
            [
                ("test-main", 11, "installed", "DCE.LH2701"),
                ("other", 11, "installed", "DCE.LH2701"),
                ("test-main", 10, "installed", "DCE.LH2701"),
                ("test-main", 11, "old", "DCE.LH2701"),
                ("test-main", 11, "installed", "DCE.I2701"),
            ]
        ):
            run = str(uuid4())
            if index == 0:
                correct_run = run
            if index == 3:
                fallback_run = run
            trigger = dict(account_id=config["account_id"], decision_scope=scope, instrument=symbol)
            c.execute(
                text("INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:r,CAST(:p AS jsonb))"),
                {"r": run, "p": json.dumps(trigger)},
            )
            claim = dict(
                producer_claim=dict(
                    account_id=account,
                    producer_id="internal-main",
                    decision_scope=scope,
                    config_version=version,
                    generation=generation,
                )
            )
            for role, content in (
                ("arch007:producer-claim", claim),
                (
                    "main_synthesize",
                    dict(
                        implementation_kind="LLM_PROVIDER",
                        status="COMPLETED",
                        input=dict(snapshot=trigger, allowed_refs=["source:actual"]),
                    ),
                ),
            ):
                c.execute(
                    text(
                        "INSERT INTO agent_shadow.expert_trace VALUES(:r,:role,now()-(:age*interval '1 second'),:hash,CAST(:body AS jsonb))"
                    ),
                    {"r": run, "role": role, "age": 10 - index, "hash": str(index) * 64, "body": json.dumps(content)},
                )
    adapter = InstalledMainResearchAdapter(engine, config)
    result = adapter._facts("DCE.LH2701")
    assert result["source"]["run_id"] == correct_run
    assert result["current"]["cash"] == "100000"
    assert result["current"]["stop_fence_present"] is True
    assert result["current"]["contract_counts"] == [
        dict(instrument="DCE.LH2701", open_lots=0, working_orders=0),
        dict(instrument="DCE.I2701", open_lots=1, working_orders=0),
    ]
    assert "secret-never-returned" not in json.dumps(result)
    assert result["current"]["live_ram_observed"] is False
    assert result["source"]["selection"] == "CURRENT_INSTALLED_GENERATION"
    with engine.begin() as c:
        c.execute(text("UPDATE fao.arch_producer_binding SET generation=12"))
    fallback = adapter._facts("DCE.LH2701")
    assert fallback["source"]["run_id"] == fallback_run
    assert fallback["source"]["selection"] == "HISTORICAL_SAME_SCOPE_EXACT_CONTRACT"
    assert fallback["source"]["original_producer_claim"]["config_version"] == "old"
    assert fallback["source"]["original_producer_claim"]["generation"] == 11
    with engine.begin() as c:
        c.execute(text("UPDATE fao.arch_producer_binding SET generation=11"))
    # Latest oversized input must block; it cannot silently fall back to older success.
    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE agent_shadow.expert_trace SET content=jsonb_set(content,'{input}',CAST(:large AS jsonb)) WHERE run_id=:run AND task_key='main_synthesize'"
            ),
            {"large": json.dumps({"oversized": "x" * 1_048_576}), "run": correct_run},
        )
    with pytest.raises(ValueError, match="CURRENT_GENERATION_FROZEN_INPUT_UNAVAILABLE"):
        adapter._facts("DCE.LH2701")
    engine.dispose()
