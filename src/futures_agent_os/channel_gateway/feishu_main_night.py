"""One explicitly pinned natural night-session observation; no trading/model ports."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from futures_agent_os.learning_review.arch_learning import normalized
from .contracts import OutboundNotification
from .durable import PostgresGatewayStore
from .feishu_main_activity import _aware
from .feishu_main_push import binding_key
from .grok_pull import digest
from .lh_i_operator_overview import validate_config

SH = ZoneInfo("Asia/Shanghai")
TERMINAL = {"COMPLETED", "DEFERRED", "FAILED"}
MAIN_ROLES = {"main_select", "main_synthesize"}
POST_CLOSE_GRACE = timedelta(minutes=5)


def validate_observation(config: dict[str, Any], observation: dict[str, Any]) -> dict[str, Any]:
    instruments = validate_config(config)
    required = {
        "schema_version",
        "observation_id",
        "instrument",
        "starts_at",
        "ends_at",
        "config_version",
        "generation",
    }
    if set(observation) != required or observation["schema_version"] != "feishu-main-night-observation/1":
        raise ValueError("EXACT_NIGHT_OBSERVATION_REQUIRED")
    start, end = (_aware(datetime.fromisoformat(observation[k])) for k in ("starts_at", "ends_at"))
    local_start, local_end = start.astimezone(SH), end.astimezone(SH)
    if (
        not isinstance(observation["observation_id"], str)
        or not observation["observation_id"].strip()
        or observation["instrument"] not in instruments
        or observation["config_version"] != config["config_version"]
        or type(observation["generation"]) is not int
        or observation["generation"] < 1
        or not start < end <= start + timedelta(hours=2)
        or local_start.date() != local_end.date()
        or local_start.hour < 21
        or local_end.hour > 23
        or (local_end.hour == 23 and (local_end.minute or local_end.second or local_end.microsecond))
    ):
        raise ValueError("EXACT_PINNED_NIGHT_SESSION_REQUIRED")
    return observation | dict(starts_at=start.isoformat(), ends_at=end.isoformat())


def night_sources(engine: Engine, config: dict[str, Any], observation: dict[str, Any]) -> list[dict[str, Any]]:
    pin = validate_observation(config, observation)
    p: dict[str, Any] = dict(
        account=config["account_id"].removeprefix("simulation_account_"),
        typed=config["account_id"],
        scope=config["decision_scope"],
        config=pin["config_version"],
        generation=pin["generation"],
        strategy=config["strategy_ref"],
        instrument=pin["instrument"],
        start=datetime.fromisoformat(pin["starts_at"]),
        end=datetime.fromisoformat(pin["ends_at"]),
    )
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        c.execute(text("SET TRANSACTION READ ONLY"))
        c.execute(text("SET LOCAL statement_timeout='10s'"))

        def rows(sql: str) -> list[dict[str, Any]]:
            return [dict(row) for row in c.execute(text(sql), p).mappings()]

        binding = rows("""SELECT /* night:binding */ producer_id,config_version,generation,updated_at
            FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope""")
        if len(binding) != 1:
            raise ValueError("PINNED_NIGHT_PRODUCER_REQUIRED")
        if (
            binding[0]["producer_id"] != "internal-main"
            or binding[0]["config_version"] != p["config"]
            or binding[0]["generation"] != p["generation"]
        ):
            raise ValueError("PINNED_NIGHT_PRODUCER_REQUIRED")
        if not rows("""SELECT /* night:strategy */ 1 AS present FROM fao.arch_producer_strategy
            WHERE account_id::text=:account AND decision_scope=:scope AND strategy_ref=:strategy"""):
            raise ValueError("EXACT_INSTALLED_STRATEGY_REQUIRED")
        if not rows(
            """SELECT /* night:account */ 1 AS present FROM fao.grok_simulation_account WHERE account_id::text=:account"""
        ):
            raise ValueError("EXACT_CANONICAL_ACCOUNT_REQUIRED")
        p["binding_at"] = binding[0]["updated_at"]
        runs = rows("""SELECT /* night:runs */ r.run_id,r.run_status,r.current_stage,r.created_at,r.updated_at,
            r.trigger_origin,r.trigger_idempotency_key,
            (SELECT pc.content->'producer_claim' FROM agent_shadow.expert_trace pc
                WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim') AS producer_claim
            FROM agent_checkpoint.v3_autonomy_workflow_run r
            WHERE r.created_at>=:start AND r.created_at<:end AND r.created_at>=:binding_at
            AND r.trigger_payload->>'account_id' IN (:account,:typed)
            AND r.trigger_payload->>'decision_scope'=:scope
            AND upper(r.trigger_payload->>'instrument')=:instrument
            AND r.trigger_origin IN ('SCHEDULE','MARKET','ACCOUNT','SYSTEM')
            AND r.trigger_idempotency_key LIKE 'arch002:%'
            AND (EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
                AND pc.task_key='arch007:producer-claim'
                AND pc.content->'producer_claim'->>'producer_id'='internal-main'
                AND pc.content->'producer_claim'->>'account_id'=:account
                AND pc.content->'producer_claim'->>'decision_scope'=:scope
                AND pc.content->'producer_claim'->>'config_version'=:config
                AND pc.content->'producer_claim'->>'generation'=CAST(:generation AS text))
            OR NOT EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
                AND pc.task_key='arch007:producer-claim')) ORDER BY r.created_at,r.run_id""")
        if not runs:
            return []
        by_run = {str(r["run_id"]): r for r in runs}
        p["runs"] = list(by_run)
        for run in runs:
            run.update(calls=[], results=[], snapshot=None)
        for row in rows("""WITH selected AS MATERIALIZED (SELECT run_id,kind,content,content_sha256
            FROM agent_shadow.artifact WHERE run_id=ANY(CAST(:runs AS uuid[])))
            SELECT /* night:artifacts */ run_id,kind,content_sha256,
                CASE WHEN kind='SNAPSHOT' THEN jsonb_build_object(
                    'source',content->'source','quality_level',content->'quality_level','expired',content->'expired',
                    'snapshot_at',content->'snapshot_at','instrument',content->'instrument',
                    'account_id',content->'account_id','decision_scope',content->'decision_scope',
                    'quote_records',content->'quote_records') ELSE jsonb_build_object(
                    'decision',content->'decision','summary',content->'summary','failure_code',content->'failure_code',
                    'owner_reason',content->'internal_runtime'->'reason','owner_outcome',content->'internal_runtime'->'outcome') END AS facts
                FROM selected WHERE kind IN ('SNAPSHOT','OPPORTUNITY_SCAN')"""):
            run = by_run[str(row["run_id"])]
            if row["kind"] == "SNAPSHOT":
                run["snapshot"] = row["facts"] | dict(content_sha256=row["content_sha256"])
            else:
                run["results"].append(row["facts"])
        for row in rows("""WITH selected AS MATERIALIZED (SELECT run_id,task_key,content
            FROM agent_shadow.expert_trace WHERE run_id=ANY(CAST(:runs AS uuid[]))
                AND task_key IN ('main_select','main_synthesize'))
            SELECT /* night:calls */ run_id,task_key,content->>'status' AS status,
                content->>'failure_code' AS failure_code,content->'output'->>'decision' AS decision,
                content->'output'->>'summary' AS summary,content->'provider_receipt'->>'status' AS provider_status,
                content->'provider_receipt'->>'provider_response_observed' AS provider_response_observed,
                content->'provider_receipt'->'usage'->'totalTokens' AS total_tokens,content->'budget'->'tokens' AS token_cap
            FROM selected WHERE content->>'implementation_kind'='LLM_PROVIDER'"""):
            by_run[str(row["run_id"])]["calls"].append(row)
        return normalized(runs)


def qualified_snapshot(run: dict[str, Any], pin: dict[str, Any], config: dict[str, Any]) -> bool:
    snapshot = run.get("snapshot") or {}
    claim = run.get("producer_claim") or {}
    if any(
        claim.get(key) != value
        for key, value in dict(
            producer_id="internal-main",
            account_id=config["account_id"].removeprefix("simulation_account_"),
            decision_scope=config["decision_scope"],
            config_version=pin["config_version"],
            generation=pin["generation"],
        ).items()
    ):
        return False
    if (
        snapshot.get("source") != "qualified_ram_q4_bid_ask_quotes"
        or snapshot.get("quality_level") != "Q4_EXECUTION"
        or snapshot.get("expired") is not False
        or snapshot.get("instrument") != pin["instrument"]
        or snapshot.get("account_id")
        not in {config["account_id"], config["account_id"].removeprefix("simulation_account_")}
        or snapshot.get("decision_scope") != config["decision_scope"]
        or not snapshot.get("quote_records")
    ):
        return False
    try:
        at = _aware(datetime.fromisoformat(snapshot["snapshot_at"]))
        start, end = (_aware(datetime.fromisoformat(pin[k])) for k in ("starts_at", "ends_at"))
        return start <= at < end and all(
            start - timedelta(seconds=30) <= _aware(datetime.fromisoformat(q["as_of"])) <= at
            and at - _aware(datetime.fromisoformat(q["as_of"])) <= timedelta(seconds=30)
            for q in snapshot["quote_records"]
        )
    except ValueError, KeyError, TypeError:
        return False


def choose_outcome(
    runs: list[dict[str, Any]], pin: dict[str, Any], config: dict[str, Any], now: datetime
) -> tuple[dict[str, Any] | None, str]:
    for run in sorted(runs, key=lambda r: (r["created_at"], r["run_id"])):
        if run["run_status"] not in TERMINAL:
            if now >= datetime.fromisoformat(pin["ends_at"]) + POST_CLOSE_GRACE:
                return run | dict(
                    observation_qualified=qualified_snapshot(run, pin, config)
                ), "UNFINISHED_AFTER_CLOSE_GRACE"
            return None, "WAITING_ACTIVE_FIRST_RUN"
        if qualified_snapshot(run, pin, config) and any(c["task_key"] in MAIN_ROLES for c in run["calls"]):
            return run, "FIRST_QUALIFIED_MODELED_TERMINAL"
    if now >= datetime.fromisoformat(pin["ends_at"]):
        return None, "CLOSED_WITHOUT_QUALIFIED_MODELED_TERMINAL"
    return None, "WAITING_GENUINE_ANALYSIS"


def night_text(run: dict[str, Any] | None, runs: list[dict[str, Any]], pin: dict[str, Any], source_ref: str) -> str:
    lines = [f"{pin['instrument']} 今晚首轮自然流程回报（仅研究与模拟）"]
    if run is None:
        attempts = sum(len(r["calls"]) for r in runs)
        lines += [
            "约定观察窗口已结束，未观察到合格行情与真实 Main 调用尝试同时成立的已结束流程。",
            f"记录到 {len(runs)} 轮自然流程和 {attempts} 次 Main 调用尝试。",
        ]
        reported = runs
    else:
        unfinished = run["run_status"] not in TERMINAL
        snapshot = run.get("snapshot") or {}
        quote_time = (
            datetime.fromisoformat(snapshot["snapshot_at"]).astimezone(SH).strftime("%H:%M:%S")
            if not unfinished or run.get("observation_qualified")
            else None
        )
        if unfinished:
            lines.append("观察窗口结束后已额外等待 5 分钟，最早的自然流程仍未结束。")
            if quote_time:
                lines.append(f"已核实北京时间 {quote_time} 的合格行情快照。")
            else:
                lines.append("尚未核实本轮合格行情快照。")
        else:
            labels = {"COMPLETED": "完成", "DEFERRED": "暂缓", "FAILED": "失败"}
            lines.append(
                f"自然流程{labels.get(run['run_status'], run['run_status'])}。合格行情快照为北京时间 {quote_time}。"
            )
        stages = {
            "SNAPSHOT": "资料快照",
            "OPPORTUNITY_SCAN": "机会分析",
            "DELEGATION_AND_CHALLENGE": "专家审查",
            "TRADE_PLAN": "计划形成",
            "RISK_AND_EXECUTION": "风险与模拟执行",
            "NOTIFICATION_AND_REVIEW": "通知与复盘",
        }
        lines.append(
            ("当前阶段为" if unfinished else "结束于")
            + stages.get(str(run.get("current_stage")), str(run.get("current_stage") or "未记录"))
            + "。"
        )
        lines.append("行情快照引用 " + str(snapshot.get("content_sha256") or "未记录"))
        result = run["results"][-1] if run["results"] else {}
        decision_labels = {"DEFER": "暂缓", "NO_TRADE": "不交易", "CANDIDATE": "提出候选", "TRADE": "提出交易机会"}
        if result.get("decision"):
            lines.append(
                ("已记录的阶段结论为" if unfinished else "流程结论为")
                + decision_labels.get(result["decision"], result["decision"])
                + "。"
            )
        if result.get("summary"):
            lines.append("记录说明 · " + str(result["summary"])[:600])
        if result.get("failure_code"):
            lines.append("流程失败记录 · " + str(result["failure_code"])[:100])
        if result.get("owner_reason"):
            lines.append("执行阶段记录 · " + str(result["owner_reason"])[:180])
        for role, label in (("main_select", "Main 任务选择"), ("main_synthesize", "Main 综合判断")):
            call = next((c for c in run["calls"] if c["task_key"] == role), None)
            if call is None:
                lines.append(label + "尚未观察到调用回执。")
                continue
            status = "已完成" if call.get("status") == "COMPLETED" and not call.get("failure_code") else "未完成／失败"
            receipt = (
                "已取得服务商回应"
                if call.get("provider_response_observed") in {True, "true"}
                else "未确认取得服务商回应"
            )
            lines.append(
                label
                + status
                + "，"
                + receipt
                + (f"，记录用量 {call['total_tokens']} token" if call.get("total_tokens") is not None else "")
                + "。"
            )
            provider = {"completed": "已返回完整回应", "failed": "失败", "in_progress": "进行中"}.get(
                call.get("provider_status"), "未记录明确状态"
            )
            lines.append("服务商回执显示" + provider + "。")
            if call.get("summary"):
                lines.append(label + "记录结论 · " + str(call["summary"])[:400])
            if call.get("failure_code"):
                lines.append("该环节失败记录 · " + str(call["failure_code"])[:100])
            if (
                type(call.get("total_tokens")) is int
                and type(call.get("token_cap")) is int
                and call["total_tokens"] > call["token_cap"]
            ):
                lines.append(f"记录用量超过该环节{call['token_cap']} token上限，本地未采纳该输出。")
        reported = [run]
        earlier = [
            r for r in runs if (r["created_at"], r["run_id"]) < (run["created_at"], run["run_id"]) and not r["calls"]
        ]
        if earlier:
            lines.append(f"此前有 {len(earlier)} 轮在 Main 调用前结束。")
    for item in reported:
        lines.append("流程 " + item["run_id"])
    lines.append("来源 " + source_ref)
    return "\n".join(lines)


class FeishuNightObservationProjector:
    def __init__(
        self,
        source_engine: Engine,
        queue_engine: Engine,
        config: dict[str, Any],
        conversation_id: str,
        observation: dict[str, Any],
    ) -> None:
        self.pin = validate_observation(config, observation)
        stable = binding_key(config, conversation_id)
        self.activity_key = "activity:" + stable
        self.key = "night:" + digest(
            [stable, self.pin["observation_id"], self.pin["instrument"], self.pin["starts_at"], self.pin["ends_at"]]
        )
        self.source_engine, self.queue_engine = source_engine, queue_engine
        self.config, self.conversation_id = dict(config), conversation_id
        self.store = PostgresGatewayStore(queue_engine)

    def pending(self, now: datetime | None = None) -> bool:
        instant = _aware(now or datetime.now(UTC))
        if instant < datetime.fromisoformat(self.pin["starts_at"]):
            return False
        with self.queue_engine.connect() as q:
            row = (
                q.execute(
                    text("SELECT state FROM fao.feishu_main_push_state WHERE binding_key=:key"), dict(key=self.key)
                )
                .mappings()
                .one_or_none()
            )
            return not (row and row["state"].get("done") is True)

    def run_once(self) -> int:
        with self.queue_engine.begin() as q:
            for key in (self.activity_key, self.key):
                q.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"), dict(key="feishu-push:" + key)
                )

            def get(key):
                row = (
                    q.execute(
                        text("SELECT state FROM fao.feishu_main_push_state WHERE binding_key=:key FOR UPDATE"),
                        dict(key=key),
                    )
                    .mappings()
                    .one_or_none()
                )
                return row["state"] if row else None

            previous = get(self.key)
            if previous and previous.get("pin") != self.pin:
                raise ValueError("NIGHT_PIN_CHANGED")
            if previous and previous.get("done") is True:
                return 0
            now = _aware(q.execute(text("SELECT clock_timestamp()")).scalar_one())
            if now < datetime.fromisoformat(self.pin["starts_at"]):
                return 0
            runs = night_sources(self.source_engine, self.config, self.pin)
            chosen, reason = choose_outcome(runs, self.pin, self.config, now)
            done = chosen is not None or reason == "CLOSED_WITHOUT_QUALIFIED_MODELED_TERMINAL"
            state = dict(
                version=1,
                pin=self.pin,
                done=done,
                status="QUEUED" if done else reason,
                observed_run_ids=[r["run_id"] for r in runs],
            )

            def save(key, value):
                q.execute(
                    text("""INSERT INTO fao.feishu_main_push_state
                    (binding_key,account_id,decision_scope,conversation_id,state,updated_at)
                    VALUES (:key,CAST(:account AS uuid),:scope,:conversation,CAST(:state AS jsonb),clock_timestamp())
                    ON CONFLICT(binding_key) DO UPDATE SET state=EXCLUDED.state,updated_at=EXCLUDED.updated_at"""),
                    dict(
                        key=key,
                        account=self.config["account_id"].removeprefix("simulation_account_"),
                        scope=self.config["decision_scope"],
                        conversation=self.conversation_id,
                        state=json.dumps(value, ensure_ascii=False, allow_nan=False),
                    ),
                )

            if done:
                reported = [chosen["run_id"]] if chosen else [r["run_id"] for r in runs]
                # An unfinished report fulfills only this one-shot observation.
                # Its eventual terminal workflow must remain hourly-eligible.
                terminal_ids = {r["run_id"] for r in runs if r["run_status"] in TERMINAL}
                hourly_reported = sorted(set(reported) & terminal_ids)
                activity = get(self.activity_key)
                if hourly_reported and activity is None:
                    raise ValueError("ACTIVITY_BASELINE_REQUIRED")
                if activity is not None and hourly_reported:
                    activity = deepcopy(activity)
                    activity["seen"] = sorted(set(activity["seen"]) | set(hourly_reported))
                    save(self.activity_key, activity)
                ref = "main-night:" + digest([self.key, reported, reason])
                self.store.enqueue_notification(
                    OutboundNotification(
                        "feishu",
                        self.conversation_id,
                        "INFO",
                        night_text(chosen, runs, self.pin, ref),
                        "feishu-main:" + ref,
                    ),
                    connection=q,
                )
                state.update(
                    source_ref=ref,
                    reported_run_ids=reported,
                    hourly_seen_run_ids=hourly_reported,
                    queued_at=now.isoformat(),
                )
            if state != previous:
                save(self.key, state)
            return int(done)
