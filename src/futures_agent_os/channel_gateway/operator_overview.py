"""Read-only operator facts. This module never creates a trading authorization."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Engine, text

from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument
from futures_agent_os.decision.producer_fence import require_installed_config
from futures_agent_os.learning_review.arch_learning import normalized
from .grok_pull import GrokBinding

RECENT_LIMIT = 5


def decision_explanation(traces: list[dict[str, Any]], decision: str | None) -> str:
    if any(t.get("failure_code") for t in traces):
        return "存在技术失败，不能据此判断市场没有机会；失败码及来源见模型记录。"
    if decision == "DEFER":
        return "流程暂缓；科学判断与资料缺口见最近产物，不能据此宣称系统故障或没有机会。"
    if decision == "NO_TRADE":
        return "该次模型结论为不交易；只代表所列来源及时间窗口。"
    return "请按实际决策及来源判断；摘要不授予交易权限。"


def market_explanation(service: list[dict[str, Any]], quote: list[dict[str, Any]]) -> str:
    if not service or not quote:
        return "服务或确约行情事实不可用，不能判断当前可交易。"
    if service[0]["status"] != "RUNNING":
        return "服务未处于RUNNING；休市也可能出现此状态，未据此推断永久行情故障。"
    return "已列出确约已消费行情年龄；不据全局心跳或此摘要宣称通过执行新鲜度及最终门禁。"


def overview(engine: Engine, config: dict[str, Any]) -> dict[str, Any]:
    """One MVCC snapshot, exact installed account/scope/config, SELECT only."""
    target = parse_instrument(config["instrument"].upper())
    binding = GrokBinding(config["account_id"], config["decision_scope"], (config["strategy_ref"],), "futures-agent-os")
    p: dict[str, Any] = {
        "account": binding.account_id,
        "typed": "simulation_account_" + binding.account_id,
        "scope": binding.decision_scope,
        "strategy": config["strategy_ref"],
        "instrument": target.reference_id,
        "main_symbol": "KQ.M@" + target.variety.reference_id,
        "key": binding.key,
        "conversation": binding.conversation_id,
        "limit": RECENT_LIMIT,
    }
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
        with c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            c.execute(text("SET LOCAL statement_timeout = '10s'"))
            require_installed_config(c, binding.account_id, binding.decision_scope, config["config_version"])

            def rows(sql: str) -> list[dict[str, Any]]:
                return [dict(r) for r in c.execute(text(sql), p).mappings()]

            context = rows(
                "SELECT transaction_timestamp() AS cutoff, current_setting('transaction_read_only') AS read_only, current_setting('transaction_isolation') AS isolation"
            )[0]
            p["now"] = context["cutoff"]
            producer = rows(
                "SELECT producer_id,generation,state,config_version,updated_at FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope"
            )
            if not rows(
                "SELECT 1 FROM fao.arch_producer_strategy WHERE account_id::text=:account AND decision_scope=:scope AND strategy_ref=:strategy"
            ):
                raise ValueError("EXACT_INSTALLED_STRATEGY_REQUIRED")
            account = rows(
                "SELECT account_id,daily_trading_date FROM fao.grok_simulation_account WHERE account_id::text=:account"
            )
            if len(account) != 1:
                raise ValueError("EXACT_CANONICAL_ACCOUNT_REQUIRED")
            control = rows(
                "SELECT paused,stop_token IS NOT NULL AS stop_fence_present,updated_at,request_id FROM fao.grok_operator_control WHERE singleton"
            )
            p["generation"] = producer[0]["generation"]
            p["config"] = producer[0]["config_version"]
            p["generation_since"] = producer[0]["updated_at"]
            resume = rows("""SELECT x.request_id,x.processed_at FROM fao.grok_operator_command x
                JOIN fao.grok_operator_control ctl ON ctl.request_id=x.request_id
                WHERE x.command='resume' AND x.status='COMPLETED'
                AND x.producer_claim->>'account_id'=:account AND x.producer_claim->>'decision_scope'=:scope
                AND x.producer_claim->>'config_version'=:config AND x.producer_claim->>'generation'=CAST(:generation AS text)""")
            p["since"] = resume[0]["processed_at"] if resume else None
            service = rows(
                "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
            )
            quote = rows("""SELECT snapshot_id,snapshot_sha256,instrument,event_time,available_time,processed_at,status,source_ref,
                extract(epoch FROM (:now-event_time)) AS event_age_seconds,
                extract(epoch FROM (:now-processed_at)) AS consumed_age_seconds
                FROM fao.grok_simulation_market_event WHERE upper(instrument)=:instrument AND status='CONSUMED'
                ORDER BY processed_at DESC,snapshot_id DESC LIMIT 1""")
            outages = rows(
                "SELECT outage_id,symbol,reason,started_at FROM fao.grok_simulation_outage WHERE ended_at IS NULL AND (symbol IS NULL OR upper(symbol) IN (:instrument,:main_symbol)) ORDER BY started_at LIMIT :limit"
            )
            run_scope = "r.trigger_payload->>'account_id' IN (:account,:typed) AND r.trigger_payload->>'decision_scope'=:scope AND upper(r.trigger_payload->>'instrument')=:instrument AND EXISTS(SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'account_id'=:account AND pc.content->'producer_claim'->>'decision_scope'=:scope AND pc.content->'producer_claim'->>'config_version'=:config AND pc.content->'producer_claim'->>'generation'=CAST(:generation AS text))"
            latest = rows(
                f"SELECT r.run_id,r.run_status,r.current_stage,r.created_at,r.updated_at,r.trigger_payload->>'trading_date' AS trading_date,r.trigger_payload->>'session' AS session FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE {run_scope} ORDER BY r.created_at DESC,r.run_id DESC LIMIT 1"
            )
            totals = rows(
                f"SELECT r.run_status,count(*) AS count FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE {run_scope} AND r.created_at>=:generation_since GROUP BY r.run_status"
            )
            finished = rows(
                f"SELECT r.run_id,r.run_status,r.created_at,r.updated_at FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE {run_scope} AND r.run_status<>'ACTIVE' ORDER BY r.created_at DESC,r.run_id DESC LIMIT 1"
            )
            technical_failures = rows(
                f"SELECT t.run_id,t.task_key,t.recorded_at,t.content->>'failure_code' AS failure_code,t.content->>'timeout_classification' AS timeout_classification,t.content_sha256 FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id) WHERE {run_scope} AND t.content->>'implementation_kind'='LLM_PROVIDER' AND t.content->>'failure_code' IS NOT NULL ORDER BY t.recorded_at DESC LIMIT :limit"
            )
            p["run"] = finished[0]["run_id"] if finished else (latest[0]["run_id"] if latest else None)
            traces = rows("""SELECT task_key,recorded_at,content->>'implementation_kind' AS implementation_kind,
                content->>'status' AS status,content->>'failure_code' AS failure_code,
                content->>'timeout_classification' AS timeout_classification,content_sha256,content->'output'->>'decision' AS decision,
                content->'output'->>'summary' AS summary,content->'output'->'unknowns' AS unknowns,
                content->'output'->'evidence_refs' AS evidence_refs
                FROM agent_shadow.expert_trace WHERE run_id=:run AND content->>'implementation_kind'='LLM_PROVIDER'
                ORDER BY recorded_at,task_key""")
            artifacts = rows("""SELECT kind,content_sha256,recorded_at,
                content->>'decision' AS decision,content->>'summary' AS summary,
                content->>'failure_code' AS failure_code,content->'internal_runtime'->>'reason' AS owner_reason,content->'internal_runtime'->>'outcome' AS owner_outcome,
                content->>'candidate_ready' AS candidate_ready,
                content->'research_proposal_gaps' AS research_proposal_gaps,
                content->'research_result'->>'decision' AS research_decision,
                content->'research_result'->>'summary' AS research_summary,
                content->'research_result'->'blockers' AS research_blockers
                FROM agent_shadow.artifact WHERE run_id=:run AND kind<>'SNAPSHOT' ORDER BY recorded_at,kind""")
            # Account facts are explicitly labelled account-wide; legacy orders lack decision_scope.
            lots = rows(
                "SELECT instrument,direction,quantity,opened_at FROM fao.grok_simulation_lot WHERE account_id::text=:account ORDER BY opened_at LIMIT :limit"
            )
            lot_count = rows("SELECT count(*) AS total FROM fao.grok_simulation_lot WHERE account_id::text=:account")[0]
            orders = rows(
                "SELECT order_id,instrument,direction,quantity,filled_quantity,status,accepted_at FROM fao.grok_simulation_order WHERE account_id::text=:account AND status NOT IN ('FILLED','CANCELLED','REJECTED','EXPIRED') ORDER BY accepted_at DESC LIMIT :limit"
            )
            order_totals = rows(
                "SELECT status,count(*) AS count FROM fao.grok_simulation_order WHERE account_id::text=:account GROUP BY status"
            )
            fills = rows(
                "SELECT f.fill_id,f.order_id,f.instrument,f.direction,f.quantity,f.filled_at FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account ORDER BY f.filled_at DESC,f.fill_id DESC LIMIT :limit"
            )
            fill_totals = rows(
                "SELECT count(*) AS historical_total,count(*) FILTER(WHERE f.filled_at>=:generation_since) AS since_current_generation,CASE WHEN CAST(:since AS timestamptz) IS NULL THEN NULL ELSE count(*) FILTER(WHERE f.filled_at>=:since) END AS since_resume FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account"
            )[0]
            learning = rows(
                "SELECT count(*) AS reviewed_total,CASE WHEN CAST(:since AS timestamptz) IS NULL THEN NULL ELSE count(*) FILTER(WHERE reviewed_at>=:since) END AS since_resume FROM fao.arch_learning_episode WHERE account_id::text=:account"
            )[0]
            learning_work = rows(
                "SELECT w.phase,count(*) AS count FROM agent_shadow.learning_work w WHERE EXISTS(SELECT 1 FROM fao.arch_learning_episode e WHERE e.episode_key=w.episode_key AND e.account_id::text=:account) OR EXISTS(SELECT 1 FROM fao.grok_simulation_order o WHERE o.account_id::text=:account AND o.source_ref='local-simulation:protection' AND split_part(o.request_key,':',2)=w.episode_key) GROUP BY w.phase"
            )
            legacy_review = rows(
                "SELECT count(*) AS reviewed_total FROM fao.grok_operator_review v JOIN fao.grok_simulation_fill f USING(fill_id) JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account"
            )[0]
            learning_stages = rows(
                "SELECT count(*) AS reviewed_total,count(f.episode_key) AS frozen_total,count(r.episode_key) AS result_total FROM fao.arch_learning_episode e LEFT JOIN fao.arch_learning_freeze f USING(episode_key) LEFT JOIN fao.arch_learning_result r USING(episode_key) WHERE e.account_id::text=:account"
            )[0]
            research = rows(
                "SELECT state,count(*) AS count FROM agent_checkpoint.research_refresh_job WHERE scope->>'account_id' IN (:account,:typed) AND scope->>'decision_scope'=:scope AND scope->>'strategy_ref'=:strategy AND upper(scope->>'instrument')=:instrument GROUP BY state"
            )
            research_recent = rows("""SELECT job_key,state,source_attempts,created_at,updated_at,scope->>'last_completed_close' AS last_completed_close,
                scope->>'target_close' AS target_close,checkpoint->'outcome'->>'reason' AS reason
                FROM agent_checkpoint.research_refresh_job WHERE scope->>'account_id' IN (:account,:typed) AND scope->>'decision_scope'=:scope
                AND scope->>'strategy_ref'=:strategy AND upper(scope->>'instrument')=:instrument ORDER BY created_at DESC LIMIT :limit""")
            bot_scope = (
                "o.channel='grok' AND o.conversation_id=:conversation AND o.payload->'payload'->>'binding_key'=:key"
            )
            bot = rows(f"""SELECT count(*) AS total,count(r.outbox_id) AS sent,
                count(*) FILTER(WHERE r.outbox_id IS NULL) AS unsent,
                count(*) FILTER(WHERE o.delivery_state='PENDING') AS pending,
                count(*) FILTER(WHERE o.delivery_state='IN_FLIGHT') AS in_flight,
                count(*) FILTER(WHERE o.delivery_state='IN_FLIGHT' AND o.lease_expires_at<:now) AS expired_leases,
                max(r.acknowledged_at) AS latest_sent,max(o.created_at) AS latest_recorded
                FROM fao.outbox o LEFT JOIN fao.grok_channel_receipt r USING(outbox_id) WHERE {bot_scope}""")[0]
            attempts = rows(
                f"SELECT max(a.started_at) AS latest_pull FROM fao.outbox_delivery_attempt a JOIN fao.outbox o USING(outbox_id) WHERE {bot_scope}"
            )[0]
            result = {
                "schema": "arch008.operator-overview/1",
                "boundary": "本机研究和模拟；只读摘要，不授予交易权限",
                "snapshot": context,
                "binding": {
                    "account_id": binding.account_id,
                    "decision_scope": binding.decision_scope,
                    "instrument": p["instrument"],
                    "producer": producer,
                },
                "当前行情和门禁": {
                    "service": service,
                    "exact_consumed_quote": quote,
                    "open_outages_recent": outages,
                    "control": control,
                    "解释": market_explanation(service, quote),
                    "execution_finalgate": "NOT_EVALUATED；真实提交时由owner重取事实及既有门禁",
                },
                "最近在想什么": {
                    "latest_workflow": latest,
                    "latest_finished_workflow": finished,
                    "analysis_run_id": p["run"],
                    "analysis_basis": "最近已终态流程；没有终态时才显示当前流程，不能冒称运行中模型已完成",
                    "recent_technical_failures": technical_failures,
                    "model_records": traces,
                    "artifacts": artifacts,
                    "workflow_table_ref": "agent_checkpoint.v3_autonomy_workflow_run:" + str(p["run"])
                    if latest
                    else None,
                    "解释": decision_explanation(
                        traces, next((t.get("decision") for t in reversed(traces) if t.get("decision")), None)
                    ),
                    "current_generation_workflow_totals": totals,
                },
                "有没有交易": {
                    "fact_scope": "该canonical账户全量；历史订单无scope字段，不冒称新代策略业绩",
                    "since_resume": resume,
                    "current_generation_cutoff": p["generation_since"],
                    "historical_and_new_fills": fill_totals,
                    "recent_fills": fills,
                    "lots_total": lot_count["total"],
                    "recent_lots": lots,
                    "order_status_totals": order_totals,
                    "working_order_total": sum(
                        r["count"]
                        for r in order_totals
                        if r["status"] not in {"FILLED", "CANCELLED", "REJECTED", "EXPIRED"}
                    ),
                    "recent_working_orders": orders,
                },
                "复盘与学习": {
                    "fact_scope": "canonical账户；研究job另按精确scope/strategy/instrument",
                    "canonical_reviews": learning,
                    "legacy_operator_reviews": legacy_review,
                    "canonical_learning_stage_totals": learning_stages,
                    "learning_work_phase_totals": learning_work,
                    "research_job_state_totals": research,
                    "recent_research_jobs": research_recent,
                    "限制": "零新增成交不等于已有新复盘；回溯实验结论不等于可交易策略资格",
                },
                "Bot为什么没反馈": {
                    **bot,
                    **attempts,
                    "解释": "本机delivery只登记来源；需正确Bot主动pull及精确ACK才算SENT。无新attempt不能归为行情停机。",
                    "provider_ack": "UNOBSERVED",
                    "user_read": "UNOBSERVED",
                },
                "list_limits": {
                    "recent_lists_limit": RECENT_LIMIT,
                    "all_totals": "全量SQL聚合，无列表截断计数",
                    "new_counts_baseline": "仅当前控制记录指向且producer claim精确匹配的COMPLETED resume；缺少claim时为null。另列当前generation激活时间及成交计数",
                },
            }
            return normalized(result)
