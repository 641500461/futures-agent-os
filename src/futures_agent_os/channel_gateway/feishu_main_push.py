"""Committed Main/owner facts to a separate durable Feishu transport database.

The source connection is always read-only. Projection checkpoints and outbox
writes share a transport transaction; no business owner or model is invoked.
The initial snapshot is a baseline, not a historical notification replay.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from sqlalchemy import Engine, text

from futures_agent_os.learning_review.arch_learning import normalized

from .contracts import OutboundNotification
from .durable import PostgresGatewayStore
from .grok_pull import digest
from .lh_i_operator_overview import validate_config


def binding_key(config: dict[str, Any], conversation_id: str) -> str:
    validate_config(config)
    if not conversation_id.strip():
        raise ValueError("EXACT_FEISHU_CONVERSATION_REQUIRED")
    # Config/generation changes must not reset delivery history.
    return digest([config["account_id"], config["decision_scope"], conversation_id])


def committed_sources(
    engine: Engine,
    config: dict[str, Any],
    *,
    known_model_call_refs: tuple[str, ...] = (),
    latest_main_candidate_limit: int | None = None,
    model_call_ref: str | None = None,
) -> list[dict[str, Any]]:
    """Read eligible contracts and their exact account/scope in one SQL snapshot.

    There is deliberately no timestamp watermark or current-generation filter:
    a previous generation can finish committing after a transport poll. The
    checkpoint remembers source identities instead, including suppressed facts.
    """
    instruments = validate_config(config)
    p = dict(
        account=config["account_id"].removeprefix("simulation_account_"),
        typed=config["account_id"],
        scope=config["decision_scope"],
        strategy=config["strategy_ref"],
        config=config["config_version"],
        instruments=list(instruments),
        known_model_call_refs=list(known_model_call_refs),
        model_call_ref=model_call_ref,
    )
    result: list[dict[str, Any]] = []
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
        with c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            c.execute(text("SET LOCAL statement_timeout = '10s'"))

            def rows(sql: str) -> list[dict[str, Any]]:
                return [dict(row) for row in c.execute(text(sql), p).mappings()]

            binding = rows("""SELECT /* feishu-push:binding */ producer_id,config_version,generation,state,updated_at
                FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope""")
            if (
                len(binding) != 1
                or binding[0]["producer_id"] != "internal-main"
                or binding[0]["config_version"] != p["config"]
            ):
                raise ValueError("EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED")
            if not rows("""SELECT /* feishu-push:strategy */ 1 AS present FROM fao.arch_producer_strategy
                WHERE account_id::text=:account AND decision_scope=:scope AND strategy_ref=:strategy"""):
                raise ValueError("EXACT_INSTALLED_STRATEGY_REQUIRED")
            account = rows("""SELECT /* feishu-push:account */ config_sha256,updated_at
                FROM fao.grok_simulation_account WHERE account_id::text=:account""")
            if len(account) != 1:
                raise ValueError("EXACT_CANONICAL_ACCOUNT_REQUIRED")

            def add(ref: str, kind: str, row: dict[str, Any], *, instrument: str = "", at: Any = None) -> None:
                result.append(
                    dict(source_ref=ref, kind=kind, instrument=instrument, recorded_at=at, facts=normalized(row))
                )

            # Claims bind each run to the stable scope. Do not filter by current
            # generation/config: that would drop committed in-flight completions.
            run_scope = """r.trigger_payload->>'account_id' IN (:account,:typed)
                AND r.trigger_payload->>'decision_scope'=:scope
                AND upper(r.trigger_payload->>'instrument')=ANY(CAST(:instruments AS text[]))
                AND EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
                    AND pc.task_key='arch007:producer-claim'
                    AND pc.content->'producer_claim'->>'producer_id'='internal-main'
                    AND pc.content->'producer_claim'->>'account_id'=:account
                    AND pc.content->'producer_claim'->>'decision_scope'=:scope)"""
            # Model traces are append-only (0029 SELECT/INSERT grants;
            # PostgresExpertJournal.put uses INSERT ON CONFLICT DO NOTHING).
            # Materialize only unseen identities before touching large JSONB;
            # never use event timestamps, so late commits remain eligible.
            candidates = """SELECT run_id,task_key,recorded_at,content FROM agent_shadow.expert_trace
                WHERE task_key<>'arch007:producer-claim'
                AND NOT ('main-call:'||run_id::text||':'||task_key=ANY(CAST(:known_model_call_refs AS text[])))
                AND (CAST(:model_call_ref AS text) IS NULL
                    OR 'main-call:'||run_id::text||':'||task_key=CAST(:model_call_ref AS text))"""
            if latest_main_candidate_limit is not None:
                if not 1 <= latest_main_candidate_limit <= 100:
                    raise ValueError("LATEST_MAIN_CANDIDATE_LIMIT_MUST_BE_1_TO_100")
                p["latest_limit"] = latest_main_candidate_limit
                candidates = f"""SELECT run_id,task_key,recorded_at,content FROM (
                    SELECT t.run_id,t.task_key,t.recorded_at,t.content,
                    row_number() OVER(PARTITION BY upper(r.trigger_payload->>'instrument')
                        ORDER BY t.recorded_at DESC,t.run_id DESC,t.task_key) AS recency
                    FROM agent_shadow.expert_trace t JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id)
                    WHERE {run_scope} AND t.task_key IN ('main_select','main_synthesize','post_trade_main')
                    ) bounded WHERE recency<=:latest_limit"""
            for row in rows(f"""WITH unobserved_calls AS MATERIALIZED (
                {candidates}
                ) SELECT /* feishu-push:calls */ t.run_id,t.task_key,t.recorded_at,
                t.content->>'status' AS status,t.content->>'failure_code' AS failure_code,
                t.content->'output'->>'decision' AS decision,t.content->'output'->>'summary' AS summary,
                t.content->'output'->'unknowns' AS unknowns,
                upper(r.trigger_payload->>'instrument') AS instrument
                FROM unobserved_calls t
                JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id)
                WHERE {run_scope} AND t.content->>'implementation_kind'='LLM_PROVIDER'"""):
                add(
                    f"main-call:{row['run_id']}:{row['task_key']}",
                    "MODEL_CALL",
                    row,
                    instrument=row["instrument"],
                    at=row["recorded_at"],
                )

            plan_scope = f"""i.requested->'plan'->>'account_id' IN (:account,:typed)
                AND i.requested->'plan'->>'strategy_ref'=:strategy
                AND upper(i.requested->'plan'->>'instrument')=ANY(CAST(:instruments AS text[]))
                AND EXISTS (SELECT 1 FROM agent_checkpoint.v3_autonomy_workflow_run r
                    WHERE i.request_key='arch007:'||r.run_id::text
                    AND upper(r.trigger_payload->>'instrument')=upper(i.requested->'plan'->>'instrument')
                    AND {run_scope})"""
            for (
                row
            ) in rows(f"""SELECT /* feishu-push:plans */ i.request_key,i.recorded_at,i.outcome,i.reason,i.order_id,
                i.requested->'plan' AS plan,i.resolved,
                upper(i.requested->'plan'->>'instrument') AS instrument FROM fao.arch_trade_intent i
                WHERE {plan_scope}"""):
                add(
                    "arch-intent:" + row["request_key"],
                    "PLAN_RESOLUTION",
                    row,
                    instrument=row["instrument"],
                    at=row["recorded_at"],
                )
            order_scope = """o.account_id::text=:account AND upper(o.instrument)=ANY(CAST(:instruments AS text[]))
                AND o.producer_claim->>'producer_id'='internal-main'
                AND o.producer_claim->>'account_id'=:account
                AND o.producer_claim->>'decision_scope'=:scope"""
            # Protection orders retain the entry plan, even when their own
            # producer claim is absent. Ownership comes from that entry order.
            plan_owner = f"""EXISTS (SELECT 1 FROM fao.grok_simulation_order o
                WHERE o.plan_id=x.plan_id AND {order_scope})"""
            for (
                row
            ) in rows(f"""SELECT /* feishu-push:orders */ x.order_id,x.plan_id,x.instrument,x.direction,x.quantity,
                x.filled_quantity,x.status,x.accepted_at,x.cancel_reason,x.stop_price,x.take_profit_price,
                x.time_limit_at,x.source_ref FROM fao.grok_simulation_order x
                WHERE x.account_id::text=:account AND upper(x.instrument)=ANY(CAST(:instruments AS text[]))
                AND {plan_owner}"""):
                add(
                    "simulation-order:" + str(row["order_id"]),
                    "ORDER",
                    row,
                    instrument=row["instrument"],
                    at=row["accepted_at"],
                )
            for row in rows(f"""SELECT /* feishu-push:fills */ f.fill_id,f.order_id,f.instrument,f.direction,
                f.quantity,f.price,f.fee,f.filled_at,x.source_ref AS order_source,
                (SELECT coalesce(jsonb_agg(jsonb_build_object('entry_id',l.entry_id,
                    'entry_type',l.entry_type,'amount',l.amount) ORDER BY l.entry_id),'[]'::jsonb)
                    FROM fao.grok_simulation_ledger l WHERE l.fill_id=f.fill_id AND l.account_id::text=:account) AS ledger
                FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order x USING(order_id)
                WHERE x.account_id::text=:account AND upper(f.instrument)=ANY(CAST(:instruments AS text[]))
                AND {plan_owner}"""):
                add(
                    "execution-fill:" + str(row["fill_id"]),
                    "FILL",
                    row,
                    instrument=row["instrument"],
                    at=row["filled_at"],
                )
            # Current position protection is an owner fact even after its entry
            # run has ended. Never copy stop tokens or arbitrary account config.
            for row in rows(f"""SELECT /* feishu-push:protection */ l.lot_id,l.instrument,l.quantity,l.stop_price,
                l.position_version,l.exit_target_quantity,l.opened_at FROM fao.grok_simulation_lot l
                JOIN fao.grok_simulation_fill f ON f.fill_id=l.source_fill_id
                JOIN fao.grok_simulation_order x ON x.order_id=f.order_id
                WHERE l.account_id::text=:account AND upper(l.instrument)=ANY(CAST(:instruments AS text[]))
                AND {plan_owner}"""):
                add(
                    "position-protection:" + str(row["lot_id"]),
                    "PROTECTION",
                    row,
                    instrument=row["instrument"],
                    at=row["opened_at"],
                )
            for row in rows("""SELECT /* feishu-push:controls */ paused,stop_token IS NOT NULL AS stop_fence_present
                FROM fao.grok_operator_control WHERE singleton"""):
                add("operator-control:" + p["account"], "CONTROL", row)
            for row in rows(
                """SELECT /* feishu-push:service */ status FROM fao.grok_simulation_service WHERE singleton"""
            ):
                add("simulation-service:" + p["account"], "SERVICE", row)
            add(
                "producer-binding:" + p["scope"],
                "PRODUCER",
                {k: binding[0][k] for k in ("generation", "state", "config_version")},
            )
            add("account-risk-config:" + p["account"], "RISK_CONFIG", {"config_sha256": account[0]["config_sha256"]})
    return normalized(result)


def latest_completed_main_sources(
    engine: Engine,
    config: dict[str, Any],
    *,
    candidate_limit: int = 20,
) -> list[dict[str, Any]]:
    """Latest actual completed Main call per eligible contract in a bounded window.

    At most candidate_limit recent Main traces per contract are decoded. If the
    bounded window has no completion, that contract is absent; this never claims
    a historical search was exhaustive or that a prior success is current health.
    """
    sources = committed_sources(engine, config, latest_main_candidate_limit=candidate_limit)
    latest: dict[str, dict[str, Any]] = {}
    for item in sources:
        facts = item["facts"]
        if item["kind"] != "MODEL_CALL" or facts.get("status") != "COMPLETED" or facts.get("failure_code"):
            continue
        instrument = item["instrument"]
        if instrument not in latest or (item["recorded_at"], item["source_ref"]) > (
            latest[instrument]["recorded_at"],
            latest[instrument]["source_ref"],
        ):
            latest[instrument] = item
    return [latest[instrument] for instrument in validate_config(config) if instrument in latest]


def lookup_committed_source(engine: Engine, config: dict[str, Any], source_ref: str) -> dict[str, Any] | None:
    """Exact lookup within the currently installed eligible scope; no fallback."""
    return next(
        (
            item
            for item in committed_sources(engine, config, model_call_ref=source_ref)
            if item["source_ref"] == source_ref
        ),
        None,
    )


def project_changes(
    previous: dict[str, Any] | None,
    sources: list[dict[str, Any]],
    instruments: tuple[str, ...],
    *,
    routine_decisions: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Pure replayable baseline/change policy. Suppressed facts remain seen."""
    state: dict[str, Any] = (
        deepcopy(previous)
        if previous is not None
        else dict(version=1, seen={}, health={}, semantic={}, instruments=[], sequence=0)
    )
    if state.get("version") != 1:
        raise ValueError("UNSUPPORTED_FEISHU_PUSH_STATE")
    baseline = previous is None
    added = set(instruments) - set(state["instruments"])
    changes: list[dict[str, Any]] = []
    for item in sorted(sources, key=lambda s: (str(s.get("recorded_at") or ""), s["source_ref"])):
        ref, kind, facts = item["source_ref"], item["kind"], item["facts"]
        fingerprint = digest({key: value for key, value in facts.items() if key != "unknowns"})
        if state["seen"].get(ref) == fingerprint:
            continue
        old = state["seen"].get(ref)
        state["seen"][ref] = fingerprint
        muted = baseline or item.get("instrument") in added
        if kind == "MODEL_CALL":
            health_key = f"{item['instrument']}:{facts['task_key']}"
            stamp = [str(item.get("recorded_at") or ""), ref]
            prior = state["health"].get(health_key)
            late = prior is not None and stamp <= prior["stamp"]
            failure = facts.get("failure_code") or ("FAILED" if facts.get("status") == "FAILED" else None)
            if not late and (failure or facts.get("status") == "COMPLETED"):
                state["health"][health_key] = dict(stamp=stamp, failure=failure)
            if failure:
                if not late and not muted and (not prior or failure != prior["failure"]):
                    changes.append(item | dict(kind="MODEL_FAULT"))
                continue
            if facts.get("status") != "COMPLETED":
                continue
            if not late and prior and prior["failure"] and not muted:
                changes.append(item | dict(kind="MODEL_RECOVERY"))
            if facts["task_key"] not in {"main_synthesize", "post_trade_main"}:
                continue
            semantic_key = "main-decision:" + health_key
            semantic = digest([facts.get("decision"), facts.get("summary")])
            repeated = not late and state["semantic"].get(semantic_key) == semantic
            decision = facts.get("decision")
            previous_decision = state["semantic"].get(semantic_key + ":last")
            if not late:
                state["semantic"][semantic_key] = semantic
                state["semantic"][semantic_key + ":last"] = decision
            withdrew_candidate = (
                not late and previous_decision not in {None, "NO_TRADE", "DEFER"} and decision in {"NO_TRADE", "DEFER"}
            )
            if repeated or (decision in {None, "NO_TRADE", "DEFER"} and not withdrew_candidate):
                continue
            if not routine_decisions and decision != "ESCALATE":
                continue
            item = item | dict(kind="MAIN_DECISION")
        elif kind == "PLAN_RESOLUTION":
            key = "plan-outcome:" + item["instrument"]
            semantic = digest([facts.get("outcome"), facts.get("reason")])
            repeated = state["semantic"].get(key) == semantic
            state["semantic"][key] = semantic
            if repeated and facts.get("outcome") != "RESOLVED":
                continue
        elif kind == "PROTECTION" and old is None:
            continue  # entry order/fill already carries initial protection
        if not muted:
            changes.append(item)
    for item in changes:
        state["sequence"] = state.get("sequence", 0) + 1
        item["sequence"] = state["sequence"]
    state["instruments"] = list(instruments)
    return state, changes


def notification_text(item: dict[str, Any]) -> str:
    f, kind = item["facts"], item["kind"]
    label = {
        "MAIN_DECISION": "Main 重要判断（提案）",
        "MODEL_FAULT": "模型调用故障",
        "MODEL_RECOVERY": "模型调用恢复",
        "PLAN_RESOLUTION": "计划审查结果",
        "ORDER": "模拟订单变化",
        "FILL": "模拟成交（已提交）",
        "PROTECTION": "持仓保护变化",
        "CONTROL": "模拟控制变化",
        "SERVICE": "模拟服务状态变化",
        "PRODUCER": "Main 运行状态变化",
        "RISK_CONFIG": "账户风险配置变化",
    }[kind]
    lines = [label + (" · " + item["instrument"] if item.get("instrument") else "")]
    if item.get("recorded_at"):
        lines.append("来源时点：" + str(item["recorded_at"]))
    roles = {
        "main_select": "Main 任务选择",
        "main_synthesize": "Main 综合判断",
        "post_trade_main": "Main 交易复盘",
        "strategy": "策略分析",
        "research": "研究分析",
        "market_regime": "市场状态分析",
        "risk": "风险分析",
        "portfolio": "组合分析",
        "pre_trade_critic": "交易前独立审查",
    }
    values = {
        "TRADE": "提出交易机会",
        "CANDIDATE": "发现候选机会",
        "NEED_MORE_DATA": "需要补充资料",
        "NO_TRADE": "暂不交易",
        "DEFER": "暂缓",
        "ESCALATE": "需要关注",
        "COMPLETED": "已完成",
        "FAILED": "失败",
        "RESOLVED": "计划已通过确定性审查",
        "REJECT": "计划被拒绝",
        "LONG": "多头",
        "SHORT": "空头",
        "WORKING": "等待成交",
        "PARTIALLY_FILLED": "部分成交",
        "FILLED": "全部成交",
        "CANCELLED": "已取消",
        "ACTIVE": "运行中",
        "PAUSED_NEW_OPEN": "已暂停新开仓",
        "SHADOW": "观察中",
        "RUNNING": "运行中",
        "RECOVERING": "恢复中",
        "STOPPED": "已停止",
        "STARTING": "启动中",
        "STOPPING": "停止中",
        "ERROR": "发生故障",
    }
    if f.get("task_key"):
        lines.append("环节：" + roles.get(f["task_key"], "模型分析"))
    if kind == "MODEL_RECOVERY":
        lines.append("该环节最近一次调用已完成；后续仍持续观察。")
    elif kind == "MODEL_FAULT":
        lines.append("该环节调用失败，等待后续调用恢复。")
    for key, label in (
        ("decision", "判断"),
        ("summary", "说明"),
        ("outcome", "裁决"),
        ("status", "状态"),
        ("direction", "方向"),
        ("quantity", "数量（手）"),
        ("price", "成交价"),
        ("fee", "费用"),
        ("filled_quantity", "已成交（手）"),
        ("stop_price", "止损价"),
        ("take_profit_price", "止盈价"),
        ("time_limit_at", "最晚退出时间"),
        ("exit_target_quantity", "减仓后目标（手）"),
        ("state", "状态"),
    ):
        if f.get(key) is not None:
            value = str(f[key])
            lines.append(label + "：" + values.get(value, value)[:650])
    if kind == "PLAN_RESOLUTION" and f.get("reason"):
        reason = {
            "CURRENT_PRICE_INTEGER_LOTS_STRUCTURE_STOP_PRESERVED": "已按当前价格及整手数量审查，结构止损保持。",
            "EXECUTION_FACTS_UNAVAILABLE": "当前执行所需事实暂不可用。",
        }.get(f["reason"], "具体依据已记录，可发送来源引用查询。")
        lines.append("依据：" + reason)
    if "paused" in f:
        lines.append("新开仓：" + ("已暂停" if f["paused"] else "未暂停；仍须通过风险与执行检查"))
    if "stop_fence_present" in f:
        lines.append("服务停止保护：" + ("已启用" if f["stop_fence_present"] else "未启用"))
    if kind == "RISK_CONFIG":
        lines.append("账户风险配置已更新，可发送“风险”查看当前事实。")
    lines.extend(["来源 " + item["source_ref"], "仅研究与模拟；模型提案不构成执行许可。"])
    return "\n".join(lines)


class FeishuMainPushProjector:
    def __init__(
        self,
        source_engine: Engine,
        queue_engine: Engine,
        config: dict[str, Any],
        conversation_id: str,
        *,
        routine_decisions: bool = True,
    ) -> None:
        self.instruments = validate_config(config)
        self.routine_decisions = routine_decisions
        self.key = binding_key(config, conversation_id)
        self.source_engine, self.queue_engine = source_engine, queue_engine
        self.config, self.conversation_id = dict(config), conversation_id
        self.store = PostgresGatewayStore(queue_engine)

    def run_once(self) -> int:
        with self.queue_engine.begin() as q:
            # Serializes bootstrap as well as existing checkpoint processing.
            q.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), {"key": "feishu-push:" + self.key}
            )
            row = (
                q.execute(
                    text("SELECT state FROM fao.feishu_main_push_state WHERE binding_key=:key FOR UPDATE"),
                    {"key": self.key},
                )
                .mappings()
                .one_or_none()
            )
            known_model_call_refs = tuple(
                ref for ref in (row["state"]["seen"] if row else ()) if ref.startswith("main-call:")
            )
            sources = committed_sources(
                self.source_engine,
                self.config,
                known_model_call_refs=known_model_call_refs,
            )
            state, changes = project_changes(
                row["state"] if row else None,
                sources,
                self.instruments,
                routine_decisions=self.routine_decisions,
            )
            if row is not None and state == row["state"]:
                return 0
            for item in changes:
                severity = (
                    "ACTION_REQUIRED"
                    if item["kind"] == "MODEL_FAULT"
                    else (
                        "TRADE"
                        if item["kind"] in {"ORDER", "FILL", "PLAN_RESOLUTION"}
                        else "RISK"
                        if item["kind"] in {"PROTECTION", "CONTROL", "RISK_CONFIG"}
                        else "INFO"
                    )
                )
                notification = OutboundNotification(
                    "feishu",
                    self.conversation_id,
                    severity,
                    notification_text(item),
                    "feishu-main:"
                    + digest([self.key, item["sequence"], item["source_ref"], item["kind"], item["facts"]]),
                )
                self.store.enqueue_notification(notification, connection=q)
            q.execute(
                text("""INSERT INTO fao.feishu_main_push_state
                (binding_key,account_id,decision_scope,conversation_id,state,updated_at)
                VALUES (:key,CAST(:account AS uuid),:scope,:conversation,CAST(:state AS jsonb),clock_timestamp())
                ON CONFLICT(binding_key) DO UPDATE SET state=EXCLUDED.state,updated_at=EXCLUDED.updated_at"""),
                dict(
                    key=self.key,
                    account=self.config["account_id"].removeprefix("simulation_account_"),
                    scope=self.config["decision_scope"],
                    conversation=self.conversation_id,
                    state=json.dumps(state, ensure_ascii=False, allow_nan=False),
                ),
            )
            return len(changes)
