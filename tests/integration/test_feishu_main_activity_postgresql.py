"""Activity summaries query only a disposable source database."""

import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text

from futures_agent_os.channel_gateway.feishu_main_activity import activity_sources, activity_text

URL = os.environ.get("FAO_FEISHU_ACTIVITY_TEST_URL", "")
pytestmark = pytest.mark.skipif(
    "/fao_arch008_feishu_activity_test?" not in URL, reason="dedicated disposable activity DB required"
)
ACCOUNT = "00000000-0000-7636-a58b-971d39e5c4f2"
CONFIG = dict(
    schema_version="arch007-installed-runtime/2",
    account_id="simulation_account_" + ACCOUNT,
    decision_scope="main-scope",
    strategy_ref="strategy",
    instrument="DCE.LH2701",
    instruments=["DCE.LH2701", "DCE.I2701"],
    config_version="current",
    real_routing_enabled=False,
)


def test_terminal_scope_claimless_shortcircuit_budget_and_late_unseen_identity():
    engine = create_engine(URL)
    now = datetime.now(UTC)
    expected = []
    try:
        with engine.begin() as c:
            assert c.execute(text("SELECT to_regclass('fao.arch_producer_binding')")).scalar_one() is None
            for schema in ("fao", "agent_shadow", "agent_checkpoint"):
                c.execute(text(f"CREATE SCHEMA {schema}"))
            ddl = {
                "fao.arch_producer_binding": "account_id uuid,decision_scope text,producer_id text,config_version text",
                "fao.arch_producer_strategy": "account_id uuid,decision_scope text,strategy_ref text",
                "fao.grok_simulation_account": "account_id uuid",
                "agent_checkpoint.v3_autonomy_workflow_run": "run_id uuid,run_status text,created_at timestamptz,updated_at timestamptz,trigger_payload jsonb,trigger_idempotency_key text,trigger_origin text",
                "agent_shadow.expert_trace": "run_id uuid,task_key text,content jsonb",
                "agent_shadow.artifact": "run_id uuid,kind text,content jsonb",
                "fao.arch_trade_intent": "request_key text,order_id uuid",
                "fao.grok_simulation_order": "order_id uuid,account_id uuid,plan_id uuid,instrument text,producer_claim jsonb",
                "fao.grok_simulation_fill": "fill_id uuid,order_id uuid",
            }
            for table, columns in ddl.items():
                c.execute(text(f"CREATE TABLE {table} ({columns})"))
            c.execute(
                text("INSERT INTO fao.arch_producer_binding VALUES(:a,'main-scope','internal-main','current')"),
                dict(a=ACCOUNT),
            )
            c.execute(
                text("INSERT INTO fao.arch_producer_strategy VALUES(:a,'main-scope','strategy')"), dict(a=ACCOUNT)
            )
            c.execute(text("INSERT INTO fao.grok_simulation_account VALUES(:a)"), dict(a=ACCOUNT))
            for scope, instrument, status, claim_config, origin in (
                ("main-scope", "DCE.LH2701", "DEFERRED", "current", "SCHEDULE"),
                ("main-scope", "DCE.I2701", "DEFERRED", None, "SCHEDULE"),
                ("other-scope", "DCE.LH2701", "DEFERRED", "current", "SCHEDULE"),
                ("main-scope", "DCE.LH2701", "ACTIVE", "current", "SCHEDULE"),
                ("main-scope", "SHFE.AG2612", "DEFERRED", "current", "SCHEDULE"),
                ("main-scope", "DCE.LH2701", "DEFERRED", "previous", "SCHEDULE"),
                ("main-scope", "DCE.I2701", "DEFERRED", None, "USER"),
            ):
                rid = str(uuid4())
                c.execute(
                    text(
                        "INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:id,:status,:now,:now,CAST(:payload AS jsonb),:key,:origin)"
                    ),
                    dict(
                        id=rid,
                        status=status,
                        now=now,
                        payload=json.dumps(
                            dict(account_id=CONFIG["account_id"], decision_scope=scope, instrument=instrument)
                        ),
                        key="arch002:" + rid,
                        origin=origin,
                    ),
                )
                if claim_config:
                    c.execute(
                        text(
                            "INSERT INTO agent_shadow.expert_trace VALUES(:id,'arch007:producer-claim',CAST(:content AS jsonb))"
                        ),
                        dict(
                            id=rid,
                            content=json.dumps(
                                dict(
                                    producer_claim=dict(
                                        account_id=ACCOUNT,
                                        decision_scope=scope,
                                        producer_id="internal-main",
                                        config_version=claim_config,
                                    )
                                )
                            ),
                        ),
                    )
                if claim_config == "current":
                    c.execute(
                        text("INSERT INTO agent_shadow.expert_trace VALUES(:id,'main_select',CAST(:content AS jsonb))"),
                        dict(
                            id=rid,
                            content=json.dumps(
                                dict(
                                    implementation_kind="LLM_PROVIDER",
                                    status="DEFERRED",
                                    failure_code="ValueError",
                                    budget=dict(tokens=32000),
                                    provider_receipt=dict(usage=dict(totalTokens=33000)),
                                )
                            ),
                        ),
                    )
                c.execute(
                    text("INSERT INTO agent_shadow.artifact VALUES(:id,'OPPORTUNITY_SCAN',CAST(:content AS jsonb))"),
                    dict(
                        id=rid,
                        content=json.dumps(
                            dict(
                                decision="DEFER",
                                failure_code="EXPIRED_OR_NO_SOURCE" if not claim_config else None,
                                research_result=dict(summary="NO_ELIGIBLE_CANDIDATE: insufficient edge"),
                            )
                        ),
                    ),
                )
                if (
                    scope == "main-scope"
                    and instrument in CONFIG["instruments"]
                    and status == "DEFERRED"
                    and claim_config in {None, "current", "previous"}
                    and origin == "SCHEDULE"
                ):
                    expected.append(rid)
        owned_order_id = str(uuid4())
        with engine.begin() as c:
            # A completed model decision and its actual same-run frozen inputs,
            # shaped like the natural LH partial-window run. Other runs have
            # different faults and must not borrow this rationale or material.
            c.execute(
                text("INSERT INTO agent_shadow.expert_trace VALUES(:id,'main_select',CAST(:content AS jsonb))"),
                dict(id=expected[2], content=json.dumps(dict(implementation_kind="LLM_PROVIDER", status="COMPLETED"))),
            )
            c.execute(
                text("UPDATE agent_shadow.artifact SET content=CAST(:content AS jsonb) WHERE run_id=:id"),
                dict(
                    id=expected[2],
                    content=json.dumps(
                        dict(
                            decision="NO_TRADE",
                            research_result=dict(
                                summary=(
                                    "NO_ELIGIBLE_CANDIDATE: NEED_MORE_DATA:quotes. The window contains only one partial-minute "
                                    "sample: 10035 bid for 5 and 10040 ask for 45. That shows ask-heavy displayed size at one "
                                    "instant, not persistence or a directional edge after costs."
                                )
                            ),
                            strategy_data_assessment=dict(status="BLOCKED", gaps=["NEED_MORE_DATA:quotes"]),
                        )
                    ),
                ),
            )
            c.execute(
                text("INSERT INTO agent_shadow.artifact VALUES(:id,'SNAPSHOT',CAST(:content AS jsonb))"),
                dict(
                    id=expected[2],
                    content=json.dumps(
                        dict(
                            quote_records=[dict(bid_price="10035.0", ask_price="10040.0", bid_size="5", ask_size="45")],
                            research_quote_window=dict(status="WARMUP", records=[dict(bid_price="10035.0")]),
                            research_bar_series={"60": dict(research_bars=[]), "300": dict(research_bars=[])},
                            private_unneeded_field="must not project whole snapshot",
                        )
                    ),
                ),
            )
            c.execute(
                text(
                    "INSERT INTO fao.grok_simulation_order VALUES(:order_id,:account,:plan,'DCE.LH2701',CAST(:claim AS jsonb))"
                ),
                dict(
                    order_id=owned_order_id,
                    account=ACCOUNT,
                    plan=str(uuid4()),
                    claim=json.dumps(
                        dict(producer_id="internal-main", account_id=ACCOUNT, decision_scope="main-scope")
                    ),
                ),
            )
            c.execute(
                text("INSERT INTO fao.arch_trade_intent VALUES(:request,:order_id)"),
                dict(request="arch007:" + expected[0], order_id=owned_order_id),
            )
        baseline = activity_sources(engine, CONFIG, include_details=False)
        assert {r["run_id"] for r in baseline} == set(expected)
        assert all("calls" not in r for r in baseline)
        items = activity_sources(engine, CONFIG, details_since=now - timedelta(hours=1))
        assert {r["run_id"] for r in items} == set(expected)
        summary = activity_text(items, tuple(CONFIG["instruments"]), "main-activity:real-fixture")
        assert "模型异常1轮" in summary and "模型用量超过本次调用上限" in summary
        assert "数据不足或过期1轮" in summary
        assert "主动不交易1轮" in summary
        assert "看了什么：盘口采样1次；买一10035（5手）／卖一10040（45手）" in summary
        assert "1分钟K线0根；5分钟K线0根" in summary
        assert "无法判断挂单差异能否持续或在扣除成本后形成交易机会" in summary
        snapshot = next(r for r in items if r["run_id"] == expected[2])["snapshot"]
        assert snapshot["quote_samples"] == 1
        assert "private_unneeded_field" not in snapshot and "quote_records" not in snapshot
        assert "main-activity:real-fixture" not in summary
        assert next(r for r in items if r["run_id"] == expected[0])["results"][0]["research_summary"] == (
            "NO_ELIGIBLE_CANDIDATE: insufficient edge"
        )
        assert "关联模拟订单1笔、成交0笔" in summary
        assert next(r for r in items if r["run_id"] == expected[0])["orders"] == [owned_order_id]
        # Compact numeric paths are projected from this run's frozen records;
        # neither the full large snapshot nor identity fields cross the boundary.
        with engine.begin() as c:
            c.execute(
                text(
                    "UPDATE agent_shadow.artifact SET content=CAST(:content AS jsonb) WHERE run_id=:id AND kind='SNAPSHOT'"
                ),
                dict(
                    id=expected[2],
                    content=json.dumps(
                        dict(
                            research_quote_window=dict(
                                records=[
                                    dict(bid_price="9965", ask_price="9970", source_ref="private-first"),
                                    dict(bid_price="9930", ask_price="9935", source_ref="private-last"),
                                ]
                            ),
                            research_bar_series={
                                "60": dict(
                                    research_bars=[dict(open="9955", close="9940"), dict(open="9940", close="9935")]
                                ),
                                "300": dict(research_bars=[dict(open="9960", close="9930")]),
                            },
                            private_unneeded_field="still not projected",
                        )
                    ),
                ),
            )
        paths = next(r for r in activity_sources(engine, CONFIG) if r["run_id"] == expected[2])["snapshot"]
        assert paths["quote_path"] == dict(first_bid="9965", first_ask="9970", last_bid="9930", last_ask="9935")
        assert paths["minute_path"] == dict(open="9955", close="9935")
        assert paths["five_minute_path"] == dict(open="9960", close="9930")
        assert "private-first" not in json.dumps(paths) and "private_unneeded_field" not in paths
        assert activity_sources(engine, CONFIG, seen_run_ids=tuple(expected)) == []
        # Old source times do not exclude an identity newly committed after a poll.
        rid = str(uuid4())
        with engine.begin() as c:
            c.execute(
                text(
                    "INSERT INTO agent_checkpoint.v3_autonomy_workflow_run VALUES(:id,'DEFERRED',:old,:old,CAST(:payload AS jsonb),:key,'SYSTEM')"
                ),
                dict(
                    id=rid,
                    old=now - timedelta(days=1),
                    payload=json.dumps(
                        dict(account_id=CONFIG["account_id"], decision_scope="main-scope", instrument="DCE.I2701")
                    ),
                    key="arch002:" + rid,
                ),
            )
            # A previous configuration's owned run can commit after this
            # transport checkpoint, and must survive the stable binding key.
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
                                config_version="previous",
                                generation=1,
                            )
                        )
                    ),
                ),
            )
        assert [r["run_id"] for r in activity_sources(engine, CONFIG, seen_run_ids=tuple(expected))] == [rid]
    finally:
        engine.dispose()
