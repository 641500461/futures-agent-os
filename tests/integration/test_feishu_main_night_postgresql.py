"""Pinned night source classification against a disposable PostgreSQL database."""

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.feishu_main_night import night_sources, choose_outcome, night_text

URL = os.environ.get("FAO_FEISHU_NIGHT_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    "/fao_arch008_feishu_night_test?" not in URL, reason="dedicated disposable night DB required"
)
ACCOUNT = "00000000-0000-7636-a58b-971d39e5c4f2"
CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id="simulation_account_" + ACCOUNT,
    decision_scope="main-scope",
    strategy_ref="strategy",
    instrument="DCE.I2701",
    instruments=["DCE.I2701", "DCE.LH2701"],
    config_version="pinned",
    real_routing_enabled=False,
)
START = datetime(2026, 11, 19, 13, tzinfo=UTC)
PIN = dict(
    schema_version="feishu-main-night-observation/1",
    observation_id="iron-ore-20261119-first-natural",
    instrument="DCE.I2701",
    starts_at=START.isoformat(),
    ends_at=(START + timedelta(hours=2)).isoformat(),
    config_version="pinned",
    generation=12,
)


def test_natural_pinned_proof_active_first_and_actual_failed_receipt():
    engine = create_engine(URL)
    ids = {}
    try:
        with engine.begin() as c:
            assert c.execute(text("SELECT to_regclass('fao.arch_producer_binding')")).scalar_one() is None
            for schema in ("fao", "agent_shadow", "agent_checkpoint"):
                c.execute(text(f"CREATE SCHEMA {schema}"))
            ddl = {
                "fao.arch_producer_binding": "account_id uuid,decision_scope text,producer_id text,config_version text,generation int,updated_at timestamptz",
                "fao.arch_producer_strategy": "account_id uuid,decision_scope text,strategy_ref text",
                "fao.grok_simulation_account": "account_id uuid",
                "agent_checkpoint.v3_autonomy_workflow_run": "run_id uuid,run_status text,current_stage text,created_at timestamptz,updated_at timestamptz,trigger_payload jsonb,trigger_origin text,trigger_idempotency_key text",
                "agent_shadow.expert_trace": "run_id uuid,task_key text,content jsonb",
                "agent_shadow.artifact": "run_id uuid,kind text,content jsonb,content_sha256 text",
            }
            for table, columns in ddl.items():
                c.execute(text(f"CREATE TABLE {table} ({columns})"))
            c.execute(
                text("INSERT INTO fao.arch_producer_binding VALUES(:a,'main-scope','internal-main','pinned',12,:at)"),
                dict(a=ACCOUNT, at=START - timedelta(hours=1)),
            )
            c.execute(
                text("INSERT INTO fao.arch_producer_strategy VALUES(:a,'main-scope','strategy')"), dict(a=ACCOUNT)
            )
            c.execute(text("INSERT INTO fao.grok_simulation_account VALUES(:a)"), dict(a=ACCOUNT))
            for name, offset, status, origin, instrument, generation, attempt in (
                ("quick", 0, "DEFERRED", "SCHEDULE", "DCE.I2701", None, False),
                ("first", 1, "ACTIVE", "SCHEDULE", "DCE.I2701", 12, True),
                ("later", 2, "DEFERRED", "MARKET", "DCE.I2701", 12, True),
                ("manual", 3, "DEFERRED", "USER", "DCE.I2701", 12, True),
                ("oldgen", 4, "DEFERRED", "SCHEDULE", "DCE.I2701", 11, True),
                ("wrongcontract", 5, "DEFERRED", "SCHEDULE", "DCE.LH2701", 12, True),
                ("beforewindow", -2, "DEFERRED", "SCHEDULE", "DCE.I2701", 12, True),
            ):
                rid = str(uuid4())
                ids[name] = rid
                at = START + timedelta(minutes=offset, seconds=5)
                c.execute(
                    text(
                        "INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:id,:status,'OPPORTUNITY_SCAN',:at,:at,CAST(:payload AS jsonb),:origin,:key)"
                    ),
                    dict(
                        id=rid,
                        status=status,
                        at=at,
                        payload=json.dumps(
                            dict(account_id=CONFIG["account_id"], decision_scope="main-scope", instrument=instrument)
                        ),
                        origin=origin,
                        key="arch002:" + rid,
                    ),
                )
                if generation:
                    c.execute(
                        text(
                            "INSERT INTO agent_shadow.expert_trace VALUES(:id,'arch007:producer-claim',CAST(:content AS jsonb))"
                        ),
                        dict(
                            id=rid,
                            content=json.dumps(
                                dict(
                                    producer_claim=dict(
                                        producer_id="internal-main",
                                        account_id=ACCOUNT,
                                        decision_scope="main-scope",
                                        config_version="pinned",
                                        generation=generation,
                                    )
                                )
                            ),
                        ),
                    )
                snapshot = dict(
                    source="qualified_ram_q4_bid_ask_quotes",
                    quality_level="Q4_EXECUTION",
                    expired=not attempt,
                    instrument=instrument,
                    account_id=CONFIG["account_id"],
                    decision_scope="main-scope",
                    snapshot_at=at.isoformat(),
                    quote_records=[dict(as_of=(at - timedelta(seconds=2)).isoformat())] if attempt else [],
                )
                for kind, content in (
                    ("SNAPSHOT", snapshot),
                    (
                        "OPPORTUNITY_SCAN",
                        dict(decision="DEFER", summary="本次模型输出未通过本地校验", failure_code="ValueError"),
                    ),
                ):
                    c.execute(
                        text(
                            "INSERT INTO agent_shadow.artifact VALUES(:id,:kind,CAST(:content AS jsonb),'actual-source-hash')"
                        ),
                        dict(id=rid, kind=kind, content=json.dumps(content)),
                    )
                if attempt:
                    call = dict(
                        implementation_kind="LLM_PROVIDER",
                        status="DEFERRED",
                        failure_code="ValueError",
                        budget=dict(tokens=32000),
                        provider_receipt=dict(
                            status="completed", provider_response_observed=True, usage=dict(totalTokens=33000)
                        ),
                    )
                    c.execute(
                        text("INSERT INTO agent_shadow.expert_trace VALUES(:id,'main_select',CAST(:content AS jsonb))"),
                        dict(id=rid, content=json.dumps(call)),
                    )
        runs = night_sources(engine, CONFIG, PIN)
        assert {r["run_id"] for r in runs} == {ids["quick"], ids["first"], ids["later"]}
        assert choose_outcome(runs, PIN, CONFIG, START + timedelta(hours=2, minutes=4)) == (
            None,
            "WAITING_ACTIVE_FIRST_RUN",
        )
        with engine.begin() as c:
            c.execute(
                text("UPDATE agent_checkpoint.v3_autonomy_workflow_run SET run_status='DEFERRED' WHERE run_id=:id"),
                dict(id=ids["first"]),
            )
        runs = night_sources(engine, CONFIG, PIN)
        chosen, reason = choose_outcome(runs, PIN, CONFIG, START + timedelta(hours=3))
        assert chosen["run_id"] == ids["first"] and reason == "FIRST_QUALIFIED_MODELED_TERMINAL"
        message = night_text(chosen, runs, PIN, "main-night:real-fixture")
        assert "Main 任务选择未完成／失败" in message and "服务商回执显示已返回完整回应" in message
        assert "超过该环节32000 token上限" in message
        assert "此前有 1 轮在 Main 调用前结束" in message
        assert ids["manual"] not in message and ids["oldgen"] not in message
    finally:
        engine.dispose()
