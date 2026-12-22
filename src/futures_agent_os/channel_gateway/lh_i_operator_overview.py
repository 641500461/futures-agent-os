"""Exact configured scope, one read-only snapshot, no trading authority."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Engine, text

from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument
from futures_agent_os.learning_review.arch_learning import normalized

LIMIT = 5


def validate_config(config: dict[str, Any]) -> tuple[str, ...]:
    symbols = config.get("instruments")
    if (
        config.get("schema_version") != "arch007-installed-runtime/2"
        or config.get("real_routing_enabled") is not False
        or any(
            not isinstance(config.get(key), str) or not config[key].strip()
            for key in ("account_id", "decision_scope", "strategy_ref", "config_version")
        )
        or not isinstance(symbols, list)
        or not symbols
        or not all(isinstance(symbol, str) for symbol in symbols)
        or len(set(symbols)) != len(symbols)
        or config.get("instrument") not in symbols
    ):
        raise ValueError("EXACT_INSTALLED_SIMULATION_CONFIG_REQUIRED")
    account = config["account_id"]
    try:
        if str(UUID(account.removeprefix("simulation_account_"))) != account.removeprefix("simulation_account_"):
            raise ValueError("Noncanonical UUID")
        if not account.startswith("simulation_account_"):
            raise ValueError("Untyped simulation account")
        for symbol in symbols:
            parse_instrument(symbol)
    except ValueError as error:
        raise ValueError("EXACT_INSTALLED_SIMULATION_CONFIG_REQUIRED") from error
    return tuple(symbols)


def summarize_calls(calls: list[dict[str, Any]]) -> dict[str, Any]:
    """Latest observed call per role; historical failures never override recovery."""
    latest: dict[str, dict[str, Any]] = {}
    failed_before: set[str] = set()
    for call in sorted(calls, key=lambda row: row["recorded_at"]):
        role = call["task_key"]
        latest[role] = call
        if call.get("failure_code") or call.get("status") == "FAILED":
            failed_before.add(role)
    failed = sorted(role for role, call in latest.items() if call.get("failure_code") or call.get("status") == "FAILED")
    completed = {
        role for role, call in latest.items() if call.get("status") == "COMPLETED" and not call.get("failure_code")
    }
    return {
        "state": "CURRENT_ROLE_CALL_FAILURES"
        if failed
        else (
            "LATEST_ROLE_CALLS_COMPLETED"
            if latest and completed == set(latest)
            else "NO_MODEL_CALL_OBSERVED"
            if not latest
            else "ROLE_CALLS_NOT_COMPLETED"
        ),
        "current_failed_roles": failed,
        "recovered_roles": sorted(completed & failed_before),
        "解释": "按角色最近一次真实模型调用区分失败与恢复；DEFER/NO_TRADE及owner拒绝不是模型调用失败。不同角色或时间的资料不足与调用失败可以并存；局部恢复不代表provider已永久修复。",
    }


def summarize_strategy_data(artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    """Project deterministic current-run assessments; never infer an order permit."""
    result = next((a for a in artifacts if a.get("kind") == "OPPORTUNITY_SCAN"), None)
    if result is None or result.get("strategy_data_assessment") is None:
        return {
            "state": "NOT_OBSERVED_FOR_LATEST_WORKFLOW",
            "selected_contract": None,
            "contracts": [],
            "background_research": {},
            "interpretation": "最新流程没有可读的策略资料判定；不能从旧实验缺口推断所有当前策略被阻断。",
        }
    keys = (
        "version",
        "binding",
        "status",
        "gaps",
        "required_roles",
        "contract_sha256",
        "qualification_ref",
        "source",
        "purpose",
    )

    def project(item):
        return {key: item.get(key) for key in keys}

    background = {}
    for role, item in (result.get("background_research_outcome") or {}).items():
        if role in {"research", "market_regime"} and isinstance(item, dict):
            background[role] = {key: item.get(key) for key in ("status", "reason", "decision", "binding", "gating")}
            background[role]["summary"] = str(item.get("summary") or "")[:650]
    return {
        "state": "OBSERVED_DETERMINISTIC_STRATEGY_DATA_ASSESSMENT",
        "run_id": result.get("run_id"),
        "recorded_at": result.get("recorded_at"),
        "selected_contract": project(result["strategy_data_assessment"]),
        "contracts": [project(item) for item in (result.get("strategy_data_assessments") or [])],
        "background_research": background,
        "interpretation": "DATA_SUFFICIENT只表示该契约所需资料足够；BLOCKED/NO_ELIGIBLE_CANDIDATE按所列精确binding/gaps解释。gating=false的后台暂缓或失败是研究待办，不是全局交易禁令；收益验证、当前报价和owner许可仍独立。",
    }


def compact_call(call: dict[str, Any], *, detail: bool) -> dict[str, Any]:
    keys = ("run_id", "task_key", "recorded_at", "content_sha256", "status", "failure_code", "timeout_classification")
    result = {key: call.get(key) for key in keys}
    if detail:
        result.update(
            decision=call.get("decision"),
            summary=str(call.get("summary") or "")[:650],
            unknowns=[str(item)[:220] for item in (call.get("unknowns") or [])[:4]],
            evidence_refs=(call.get("evidence_refs") or [])[:4],
        )
    return result


def compact_event(event: dict[str, Any]) -> dict[str, Any]:
    artifact = event.get("artifact") or {}
    keys = (
        "contract",
        "frozen_at",
        "freeze_sha256",
        "assessed_at",
        "result_sha256",
        "experiment_kind",
        "verdict",
        "data_gaps",
        "development_closed_rounds",
        "tested_future_opportunities",
        "strategy_backtest_completed",
        "activation_allowed",
        "qualification_changed",
    )
    result = {key: value for key, value in event.items() if key != "artifact"}
    result["artifact"] = {key: artifact[key] for key in keys if key in artifact}
    if "hypothesis" in artifact:
        h = artifact["hypothesis"]
        result["artifact"]["hypothesis"] = {
            key: str(h[key])[:450] for key in ("statement", "candidate", "control", "future_sample") if key in h
        }
    return result


def overview(engine: Engine, config: dict[str, Any]) -> dict[str, Any]:
    instruments = validate_config(config)
    p: dict[str, Any] = dict(
        account=config["account_id"].removeprefix("simulation_account_"),
        typed=config["account_id"],
        scope=config["decision_scope"],
        strategy=config["strategy_ref"],
        config=config["config_version"],
        limit=LIMIT,
    )
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
        with c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            c.execute(text("SET LOCAL statement_timeout = '10s'"))

            def rows(sql: str) -> list[dict[str, Any]]:
                return [dict(row) for row in c.execute(text(sql), p).mappings()]

            context = rows(
                "SELECT /* lh-i:context */ transaction_timestamp() AS cutoff,current_setting('transaction_read_only') AS read_only,current_setting('transaction_isolation') AS isolation"
            )[0]
            producer = rows(
                "SELECT /* lh-i:binding */ producer_id,config_version,generation,state,updated_at FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope"
            )
            if (
                len(producer) != 1
                or producer[0]["producer_id"] != "internal-main"
                or producer[0]["config_version"] != p["config"]
            ):
                raise ValueError("EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED")
            if not rows(
                "SELECT /* lh-i:strategy */ 1 AS present FROM fao.arch_producer_strategy WHERE account_id::text=:account AND decision_scope=:scope AND strategy_ref=:strategy"
            ):
                raise ValueError("EXACT_INSTALLED_STRATEGY_REQUIRED")
            if (
                len(
                    rows(
                        "SELECT /* lh-i:account */ account_id FROM fao.grok_simulation_account WHERE account_id::text=:account"
                    )
                )
                != 1
            ):
                raise ValueError("EXACT_CANONICAL_ACCOUNT_REQUIRED")
            p["generation"] = producer[0]["generation"]
            p["now"] = context["cutoff"]
            service = rows(
                "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
            )
            control = rows(
                "SELECT paused,stop_token IS NOT NULL AS stop_fence_present,updated_at FROM fao.grok_operator_control WHERE singleton"
            )
            analyses: dict[str, Any] = {}
            research: dict[str, Any] = {}
            market: dict[str, Any] = {}
            trading: dict[str, Any] = {}
            run_scope = "r.trigger_payload->>'account_id' IN (:account,:typed) AND r.trigger_payload->>'decision_scope'=:scope AND upper(r.trigger_payload->>'instrument')=:instrument AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'producer_id'='internal-main' AND pc.content->'producer_claim'->>'account_id'=:account AND pc.content->'producer_claim'->>'decision_scope'=:scope AND pc.content->'producer_claim'->>'config_version'=:config AND pc.content->'producer_claim'->>'generation'=CAST(:generation AS text))"
            trace_fields = "t.run_id,t.task_key,t.recorded_at,t.content_sha256,t.content->>'status' AS status,t.content->>'failure_code' AS failure_code,t.content->>'timeout_classification' AS timeout_classification,t.content->'output'->>'decision' AS decision,t.content->'output'->>'summary' AS summary,t.content->'output'->'unknowns' AS unknowns,t.content->'output'->'evidence_refs' AS evidence_refs"
            for instrument in instruments:
                p["instrument"] = instrument
                market[instrument] = rows(
                    "SELECT /* lh-i:quotes */ snapshot_id,instrument,event_time,processed_at,status,extract(epoch FROM (:now-event_time)) AS event_age_seconds FROM fao.grok_simulation_market_event WHERE upper(instrument)=:instrument AND status='CONSUMED' ORDER BY processed_at DESC,snapshot_id DESC LIMIT 1"
                )
                latest = rows(
                    f"SELECT r.run_id,r.run_status,r.current_stage,r.created_at,r.updated_at FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE {run_scope} ORDER BY r.created_at DESC,r.run_id DESC LIMIT 1"
                )
                analysis_quote = rows(
                    f"SELECT a.run_id,a.recorded_at,a.content_sha256,a.content->>'snapshot_at' AS snapshot_at,a.content->'quote_records' AS quote_records FROM agent_shadow.artifact a JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id) WHERE {run_scope} AND a.kind='SNAPSHOT' ORDER BY a.recorded_at DESC,a.run_id DESC LIMIT 1"
                )
                for quote in analysis_quote:
                    quote["quote_records"] = (quote.get("quote_records") or [])[-1:]
                market[instrument] = dict(
                    persisted_consumed_events=market[instrument],
                    latest_analysis_quote=analysis_quote,
                    live_ram_quote_status="NOT_OBSERVED_BY_READONLY_SQL",
                    interpretation="这里只展示持久化事件及最近分析所用报价，均有各自时间；RAM持续报价未被本SQL观测，空或旧记录不等于无行情，全局service心跳不证明双品种新鲜。",
                )
                calls = rows(
                    f"SELECT /* lh-i:model-calls */ * FROM (SELECT {trace_fields},row_number() OVER(PARTITION BY t.task_key ORDER BY t.recorded_at DESC,t.run_id DESC) AS role_recency FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id) WHERE {run_scope} AND t.content->>'implementation_kind'='LLM_PROVIDER') scoped WHERE role_recency<=3 ORDER BY recorded_at,task_key"
                )
                successful_main = rows(
                    f"SELECT {trace_fields} FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id) WHERE {run_scope} AND t.content->>'implementation_kind'='LLM_PROVIDER' AND t.task_key IN ('main_select','main_synthesize','post_trade_main') AND t.content->>'status'='COMPLETED' AND t.content->>'failure_code' IS NULL ORDER BY t.recorded_at DESC,t.run_id DESC LIMIT 1"
                )
                p["run"] = latest[0]["run_id"] if latest else None
                artifacts = rows(
                    "SELECT /* lh-i:artifacts */ run_id,kind,recorded_at,content_sha256,content->>'decision' AS decision,content->>'summary' AS summary,content->'strategy_data_assessment' AS strategy_data_assessment,content->'strategy_data_assessments' AS strategy_data_assessments,content->'background_research_outcome' AS background_research_outcome,content->'internal_runtime'->>'reason' AS owner_reason,content->'internal_runtime'->>'outcome' AS owner_outcome,(content ? 'full_trade_plan') AS full_trade_plan_present FROM agent_shadow.artifact WHERE run_id=:run AND kind<>'SNAPSHOT' ORDER BY recorded_at DESC,kind LIMIT :limit"
                )
                analyses[instrument] = dict(
                    latest_workflow=latest,
                    model_records=[
                        compact_call(
                            call, detail=not any(later["task_key"] == call["task_key"] for later in calls[index + 1 :])
                        )
                        for index, call in enumerate(calls)
                        if call.get("failure_code")
                        or call.get("status") == "FAILED"
                        or not any(later["task_key"] == call["task_key"] for later in calls[index + 1 :])
                    ],
                    call_health=summarize_calls(calls),
                    latest_successful_main=[compact_call(call, detail=True) for call in successful_main],
                    live_analysis_input_gap=dict(
                        source="真实LLM trace的summary/unknowns/evidence_refs",
                        detail_location="model_records/latest_successful_main 的summary/unknowns",
                        interpretation="所列调用时点的输入限制；不代表长期实验资料，也不预判后续版本仍只有单次快照",
                    ),
                    latest_workflow_artifacts=artifacts,
                    strategy_data=summarize_strategy_data(artifacts),
                    interpretation="最新流程可能在模型前因来源过期等短路；真实模型判断独立列出时间和run_id，不把旧成功当作当前执行许可。FULL_PLAN_PHASE_REQUIRED/EXPIRED_OR_NO_SOURCE为流程或owner状态，不是provider失败。",
                )
                # These legacy account tables lack decision_scope. Label this fact explicitly below.
                trading[instrument] = {
                    "totals": rows(
                        "SELECT /* lh-i:counts */ (SELECT count(*) FROM fao.grok_simulation_lot WHERE account_id::text=:account AND upper(instrument)=:instrument) AS lots_total,(SELECT count(*) FROM fao.grok_simulation_order WHERE account_id::text=:account AND upper(instrument)=:instrument AND status NOT IN ('FILLED','CANCELLED','REJECTED','EXPIRED')) AS working_orders_total,(SELECT count(*) FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account AND upper(f.instrument)=:instrument) AS fills_total"
                    )[0],
                    "recent_lots": rows(
                        "SELECT instrument,direction,quantity,opened_at FROM fao.grok_simulation_lot WHERE account_id::text=:account AND upper(instrument)=:instrument ORDER BY opened_at DESC LIMIT :limit"
                    ),
                    "recent_orders": rows(
                        "SELECT order_id,instrument,direction,quantity,filled_quantity,status,accepted_at FROM fao.grok_simulation_order WHERE account_id::text=:account AND upper(instrument)=:instrument ORDER BY accepted_at DESC,order_id DESC LIMIT :limit"
                    ),
                    "recent_fills": rows(
                        "SELECT f.fill_id,f.order_id,f.instrument,f.direction,f.quantity,f.filled_at FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account AND upper(f.instrument)=:instrument ORDER BY f.filled_at DESC,f.fill_id DESC LIMIT :limit"
                    ),
                }
                trading[instrument]["ledger_fact_totals"] = rows(
                    "SELECT l.entry_type,count(*) AS entries,sum(l.amount) AS signed_amount FROM fao.grok_simulation_ledger l JOIN fao.grok_simulation_fill f USING(fill_id) JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account AND l.account_id::text=:account AND upper(f.instrument)=:instrument GROUP BY l.entry_type ORDER BY l.entry_type"
                )
                trading[instrument]["ledger_interpretation"] = (
                    "账户该合约历史全量已实现损益与有符号费用，净已实现为REALIZED_PNL加FEE；不是模型摘要数字，也不归作Main新代策略收益。"
                )
                events = rows(
                    "SELECT event_id,event_at,payload->>'mode' AS mode,payload->'artifact' AS artifact,payload->>'freeze_event_ref' AS freeze_event_ref FROM fao.maint003_event_evidence WHERE actual_contract=:instrument AND event_at<=:now AND payload->'artifact'->>'account_id'=:typed AND payload->'artifact'->>'decision_scope'=:scope AND payload->'artifact'->>'instrument'=:instrument AND payload->>'mode' IN ('LH_I_RESEARCH_FREEZE','LH_I_RESEARCH_COVERAGE_RESULT') ORDER BY event_at DESC,event_id DESC LIMIT :limit"
                )
                jobs = rows(
                    "SELECT state,count(*) AS count FROM agent_checkpoint.research_refresh_job WHERE scope->>'account_id' IN (:account,:typed) AND scope->>'decision_scope'=:scope AND scope->>'strategy_ref'=:strategy AND upper(scope->>'instrument')=:instrument GROUP BY state"
                )
                research[instrument] = dict(
                    events=[compact_event(event) for event in events],
                    frozen_experiment_gap=dict(
                        source="持久化freeze/result事件，详见events",
                        result_event_refs=[
                            event["event_id"] for event in events if event["mode"] == "LH_I_RESEARCH_COVERAGE_RESULT"
                        ],
                        interpretation="资料充分性诊断；3个开发轮仅为动机，tested_future_opportunities以实际result为准；没有自动补证或收益回测的证据",
                    ),
                    research_job_state_totals=jobs,
                    automatic_progress="NOT_OBSERVED",
                    **{
                        "解释": "研究问题：连续两次同向、每60秒观察且盘口量差至少20%，相较单次信号能否改善扣费后表现。已发布资料检查与实际缺口见events，未发布时状态未知。需要完整入选/未入选观察、可执行退出报价路径、冻结后未触碰样本和已注册日内回放器。资料检查不等于策略收益回测；未观察到自动补资料或运行回测的证据，不能宣称正在执行。",
                        "边界": "旧六轮仅为开发动机；NEED_MORE_DATA不支持假设，不改变资格，不激活策略。",
                    },
                )
            operator_summary = {}
            for instrument in instruments:
                analysis = analyses[instrument]
                success = analysis["latest_successful_main"]
                operator_summary[instrument] = dict(
                    model_health=analysis["call_health"],
                    latest_successful_main=success[0] if success else None,
                    live_analysis_input_gap="真实summary/unknowns见最近成功Main及model_records，不等同冻结实验资料缺口",
                    frozen_experiment_gap=research[instrument]["frozen_experiment_gap"],
                    frozen_experiment_applicability="仅约束该冻结实验或精确依赖它的候选；不据此推断所有当前策略都缺资料。",
                    strategy_data=analysis["strategy_data"],
                    automatic_research_progress=research[instrument]["automatic_progress"],
                    scoped_research_jobs=research[instrument]["research_job_state_totals"],
                    account_instrument_totals=trading[instrument]["totals"],
                    ledger_fact_totals=trading[instrument]["ledger_fact_totals"],
                    market_observation="仅最近分析报价/持久事件可读，不能证明当前RAM行情新鲜或无行情",
                )
            return normalized(
                dict(
                    schema="arch008.lh-i-operator-overview/1",
                    boundary="本机研究与模拟；只读，不授予交易权限",
                    snapshot=context,
                    operator_summary=operator_summary,
                    binding=dict(
                        account_id=config["account_id"],
                        decision_scope=config["decision_scope"],
                        instruments=instruments,
                        producer=producer,
                    ),
                    **{
                        "当前行情和门禁": dict(
                            service=service,
                            control=control,
                            exact_consumed_quotes=market,
                            execution_finalgate="NOT_EVALUATED；owner实际提交时重取事实",
                        ),
                        "最近在想什么": analyses,
                        "有没有交易": dict(
                            fact_scope="精确账户与配置合约；旧订单没有scope列，不冒称Main新代策略业绩",
                            instruments=trading,
                        ),
                        "复盘后研究": research,
                        "Bot送达": dict(
                            provider_ack="UNOBSERVED",
                            user_read="UNOBSERVED",
                            explanation="本次CLI可读不等于Bot已送达；Bot送达按此配置范围核查。",
                        ),
                        "list_limits": dict(
                            recent_lists_limit=LIMIT,
                            model_calls="当前配置/generation，每角色最近3次用于恢复判别；仅显示最近调用和窗口内失败，不是完整历史计数。summary<=650字符、unknowns<=4x220字符、evidence_refs<=4；截断细节以content_sha256定位原文",
                            totals="独立SQL全量聚合，不从截断列表推算",
                        ),
                    },
                )
            )
