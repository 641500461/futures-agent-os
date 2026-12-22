"""Read-only questions and explicit Main research in one mapped Feishu DM."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from .contracts import InboundEvent, OutboundNotification
from .durable import GatewayTask, PostgresGatewayStore
from .feishu_main_push import latest_completed_main_sources, lookup_committed_source
from .lh_i_operator_overview import overview, validate_config
from .main_on_demand import MAX_QUESTION_CHARS, InstalledMainResearchAdapter

SHANGHAI = ZoneInfo("Asia/Shanghai")
REANALYZE = re.compile(r"重新(?:分析|研判)|再分析一下|按需分析|/(?:main|分析)\b", re.IGNORECASE)
NEGATED = re.compile(r"为何|为什么|有没有|没(?:有|让|看到)?|不用|不必|无需|别|不要|是否能")
LOOKING_BACK = re.compile(
    r"^\s*(?:的|了|过|有(?:什么|哪些|没有|结论|结果|无)|结果是|完成了|(?:怎么样|如何|怎么)(?:了|啦|呢|[？?]|$))"
)
REQUEST_WORDS = re.compile(r"请|麻烦|帮我|给我|能否|能不能|你能|可以|想让|想请|现在|需要")
EXACT_SOURCE = re.compile(r"(?:^|\s)来源[：: ]+([\w:.\-]+)", re.MULTILINE)
DECISIONS = {"DEFER": "暂缓", "NO_TRADE": "不交易", "TRADE": "提出模拟方案", "PLAN_READY": "形成候选方案"}
LOGGER = logging.getLogger(__name__)


def is_reanalysis(question: str) -> bool:
    request = REANALYZE.search(question)
    if request is None:
        return False
    prefix = re.split(r"[，。！？,!?\n]", question[: request.start()])[-1]
    suffix = question[request.end() :]
    if NEGATED.search(prefix) or LOOKING_BACK.match(suffix):
        return False
    return (
        not prefix.strip()
        or bool(REQUEST_WORDS.search(prefix))
        or request.group().endswith("一下")
        or suffix.lstrip().startswith("一下")
    )


def _format_time(value: Any) -> str:
    if not value:
        return "时点未记录"
    try:
        return datetime.fromisoformat(str(value)).astimezone(SHANGHAI).strftime("%m月%d日 %H:%M:%S")
    except ValueError:
        return str(value)


def _text(payload: Mapping[str, Any]) -> str:
    if payload.get("message_type") != "text" or not isinstance(payload.get("content"), str):
        return ""
    try:
        body = json.loads(payload["content"])
    except ValueError:
        return ""
    if not isinstance(body, dict) or not isinstance(body.get("text"), str):
        return ""
    return body["text"].strip()


def _source_answer(item: dict[str, Any]) -> str:
    facts = item["facts"]
    details = []
    for key, label in (
        ("summary", "Main 原摘要"),
        ("reason", "记录原因"),
        ("failure_code", "故障记录"),
        ("outcome", "裁决"),
        ("status", "状态"),
        ("direction", "方向"),
        ("quantity", "数量"),
        ("price", "价格"),
        ("fee", "费用"),
        ("stop_price", "止损"),
        ("take_profit_price", "止盈"),
    ):
        if facts.get(key) is not None:
            details.append(f"{label} {str(facts[key])[:700]}")
    if not details:
        details.append("这条来源未记录进一步原因。")
    if facts.get("unknowns"):
        details.append("当时记录的证据缺口：" + "；".join(str(item)[:220] for item in facts["unknowns"][:4]))
    return "\n".join(
        [
            f"这条模拟记录 · {item.get('instrument', '')} · {_format_time(item.get('recorded_at'))}",
            *details,
            f"来源 {item['source_ref']}",
        ]
    )


def _lookup_account_fill(engine: Engine, config: dict[str, Any], reference: str) -> dict[str, Any] | None:
    instruments = validate_config(config)
    params = {
        "fill": reference.removeprefix("fill:"),
        "account": config["account_id"].removeprefix("simulation_account_"),
        "scope": config["decision_scope"],
        "config": config["config_version"],
        "strategy": config["strategy_ref"],
        "instruments": list(instruments),
    }
    with engine.begin() as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        connection.execute(text("SET LOCAL statement_timeout = '5s'"))
        row = (
            connection.execute(
                text("""SELECT f.instrument, f.filled_at, f.direction, f.quantity,
            f.price, f.fee, o.status FROM fao.grok_simulation_fill f
            JOIN fao.grok_simulation_order o USING(order_id)
            JOIN fao.arch_producer_binding b ON b.account_id=o.account_id
            JOIN fao.arch_producer_strategy s ON s.account_id=b.account_id AND s.decision_scope=b.decision_scope
            WHERE f.fill_id::text=:fill AND o.account_id::text=:account
              AND upper(f.instrument)=ANY(CAST(:instruments AS text[])) AND b.decision_scope=:scope
              AND b.producer_id='internal-main' AND b.config_version=:config AND s.strategy_ref=:strategy"""),
                params,
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return None
    return {
        "source_ref": reference,
        "instrument": row["instrument"],
        "recorded_at": row["filled_at"],
        "facts": dict(row),
    }


def _record_answer(
    snapshot: dict[str, Any],
    question: str,
    instruments: tuple[str, ...],
    historical_sources: Callable[[], list[dict[str, Any]]],
) -> str:
    lines = [f"模拟系统记录 · {_format_time(snapshot['snapshot']['cutoff'])}（北京时间）"]
    by_contract = snapshot["operator_summary"]
    trading = snapshot["有没有交易"]["instruments"]
    analyses = snapshot["最近在想什么"]
    if re.search("成交|持仓|订单|挂单|盈亏|损益|费用|赚|亏", question):
        today = datetime.fromisoformat(snapshot["snapshot"]["cutoff"]).astimezone(SHANGHAI).date()
        for contract in instruments:
            counts = trading[contract]["totals"]
            entries = trading[contract]["ledger_fact_totals"]
            pnl = sum(
                (Decimal(str(row["signed_amount"])) for row in entries if row["entry_type"] in {"REALIZED_PNL", "FEE"}),
                Decimal(0),
            )
            lines.append(
                f"{contract} 持仓批次 {counts['lots_total']}，工作订单 {counts['working_orders_total']}，历史模拟成交 {counts['fills_total']} 笔，净已实现 {pnl:f} 元。"
            )
            fills = trading[contract]["recent_fills"]
            if "今天" in question and "成交" in question:
                recent_today = [
                    fill
                    for fill in fills
                    if datetime.fromisoformat(fill["filled_at"]).astimezone(SHANGHAI).date() == today
                ]
                if not recent_today:
                    lines.append("北京时间今天没有记录到模拟成交。")
                fills = recent_today
            if fills and re.search("最近|成交|今天", question):
                last = fills[0]
                lines.append(
                    f"最近一笔模拟成交在 {_format_time(last['filled_at'])}，{last['direction']} {last['quantity']} 手。\n来源 fill:{last['fill_id']}"
                )
        return "\n".join(lines)
    if re.search("状态|进度|运行|故障|恢复|行情|报价|在线", question):
        market = snapshot["当前行情和门禁"]
        if market["service"]:
            service = market["service"][0]
            lines.append(f"持久服务状态 {service['status']}，最后心跳 {_format_time(service['heartbeat_at'])}。")
        if market["control"]:
            control = market["control"][0]
            lines.append(f"模拟开仓{'已暂停' if control['paused'] else '未暂停'}。")
        for contract in instruments:
            failed = by_contract[contract]["model_health"]["current_failed_roles"]
            model = "，".join(failed) if failed else "无近期已记录的角色故障"
            quotes = market["exact_consumed_quotes"][contract]["latest_analysis_quote"]
            stamp = _format_time(quotes[0].get("snapshot_at")) if quotes else "暂无可读记录"
            lines.append(f"{contract} · {model}；最近分析所用报价 {stamp}。")
        lines.append("当前实时行情需要由行情服务核验。")
        return "\n".join(lines)
    history: dict[str, dict[str, Any]] | None = None
    for contract in instruments:
        state = by_contract[contract]
        decision = state["latest_successful_main"]
        if not decision:
            if history is None:
                history = {item["instrument"]: item for item in historical_sources()}
            last = history.get(contract)
            lines.append(f"{contract} 当前配置下尚无可引用的 Main 判断。")
            if last and last["facts"].get("summary"):
                lines.append("以下是同合约最近可读的历史判断。\n" + _source_answer(last))
            else:
                lines.append("最近一批历史调用中也没有找到可读的完成记录。")
            continue
        result = DECISIONS.get(decision["decision"], decision["decision"] or "已完成分析")
        lines.append(f"{contract} · {_format_time(decision['recorded_at'])} · {result}\n{decision['summary']}")
        if decision["unknowns"]:
            lines.append("当时记录的证据缺口：" + "；".join(decision["unknowns"]))
        workflow = analyses[contract]["latest_workflow"]
        if workflow and workflow[0]["run_id"] != decision["run_id"]:
            lines.append("该判断来自上一次可读模型调用，更新的流程尚无同一轮可读判断。")
        lines.append(f"来源 main-call:{decision['run_id']}:{decision['task_key']}")
    return "\n".join(lines)


class FeishuMainConversation:
    def __init__(
        self,
        store: PostgresGatewayStore,
        source: Engine,
        load_config: Callable[[], dict[str, Any]],
        *,
        actor_id: str,
        conversation_id: str,
        aliases: Mapping[str, str],
        research_factory: Callable[..., InstalledMainResearchAdapter] = InstalledMainResearchAdapter,
    ) -> None:
        self.store, self.source, self.load_config = store, source, load_config
        self.actor_id, self.conversation_id, self.aliases = actor_id, conversation_id, dict(aliases)
        self.research_factory = research_factory

    def accepts(self, event: InboundEvent) -> bool:
        return (
            event.channel == "feishu"
            and event.kind == "message"
            and event.actor_id == self.actor_id
            and event.conversation_id == self.conversation_id
            and event.payload.get("chat_type") == "p2p"
        )

    def ingest(self, event: InboundEvent) -> None:
        if self.accepts(event):
            self.store.ingest(event)

    def _context(self, parent_id: str | None) -> str:
        sql = """SELECT o.payload->>'text' FROM fao.outbox o JOIN fao.outbox_delivery_attempt a USING(outbox_id)
            WHERE o.channel='feishu' AND o.conversation_id=:chat AND a.attempt_state='DELIVERED'
              AND a.provider_message_id IS NOT NULL AND o.idempotency_key LIKE 'feishu-main:%'
              AND (CAST(:parent AS text) IS NULL OR a.provider_message_id=:parent)
            ORDER BY a.finished_at DESC LIMIT 1"""
        with self.store.engine.connect() as connection:
            return connection.execute(text(sql), {"chat": self.conversation_id, "parent": parent_id}).scalar() or ""

    def _instruments(self, question: str, config: dict[str, Any]) -> tuple[str, ...]:
        instruments = validate_config(config)
        upper = question.upper()
        return tuple(
            contract
            for contract in instruments
            if contract in upper
            or any(alias.upper() in upper and target == contract for alias, target in self.aliases.items())
        )

    def answer(self, event: InboundEvent, *, retry: bool = False) -> str:
        question = _text(event.payload)
        if not question or len(question) > MAX_QUESTION_CHARS:
            return "请用不超过 1000 字的文字追问。可以问最近的 Main 判断、模拟成交，或请 Main 重新分析某个合约。"
        if question in {"帮助", "/help"}:
            return "可以问「最近为什么暂缓」「有模拟成交吗」，也可以回复某条通知追问。说「请重新分析 + 合约」会启动一次只读 Main 研究。"
        config = self.load_config()
        configured = validate_config(config)
        selected = self._instruments(question, config)
        parent_id = event.payload.get("parent_id")
        if not isinstance(parent_id, str):
            parent_id = None
        implicit = re.search(r"为什么|当时|刚才|上一条|这条|这次|这笔|它", question)
        context = self._context(parent_id) if parent_id or (implicit and not selected) else ""
        if parent_id and not context:
            return "这条引用不在当前 Main 私聊的可核验记录中。请写出合约或消息里的来源编号。"
        if is_reanalysis(question):
            if retry:
                return "上一次重新分析在回复落库前中断，请重新发一条分析请求。"
            targets = selected or self._instruments(context, config) or configured
            if len(targets) != 1:
                return "请指定一个合约来重新分析：" + "、".join(targets) + "。"
            reply = self.research_factory(self.source, config).reanalyze(question, instrument=targets[0])
            receipt = reply.trace.get("provider_receipt")
            receipt = receipt if isinstance(receipt, dict) else {}
            usage = receipt.get("usage")
            tokens = usage.get("totalTokens") if isinstance(usage, dict) else None
            if type(tokens) is not int:
                tokens = None
            model = receipt.get("model") if reply.state == "COMPLETED" else None
            effort = receipt.get("reasoning_effort") if reply.state == "COMPLETED" else None
            LOGGER.info(
                "FEISHU_MAIN_RESEARCH state=%s contract=%s model=%s effort=%s tokens=%s source_failure=%s",
                reply.state,
                targets[0],
                model,
                effort,
                tokens,
                reply.trace.get("source_failure_class"),
            )
            return reply.text
        if re.search(r"^(?:请|帮我|现在)?\s*(?:暂停|恢复|下单|平仓|买入|卖出|加仓|撤单)", question):
            return "这个飞书私聊用于研究、解释和模拟通知。请使用原有控制入口处理模拟操作。"
        refs = EXACT_SOURCE.findall(question) or EXACT_SOURCE.findall(context)
        refs = list(dict.fromkeys(refs))
        if len(refs) == 1:
            reference = refs[0]
            item = (
                _lookup_account_fill(self.source, config, reference)
                if reference.startswith("fill:")
                else lookup_committed_source(self.source, config, reference)
            )
            if item:
                return _source_answer(item)
            if context:
                return "这条消息的原始来源目前无法读回。发送时的已记录摘要如下。\n" + context[:2000]
            return "当前配置范围内查不到这个来源。"
        if parent_id and context:
            return "这条引用的已记录内容如下。\n" + context[:2000]
        return _record_answer(
            overview(self.source, config),
            question,
            selected or configured,
            lambda: latest_completed_main_sources(self.source, config, candidate_limit=100),
        )

    def run_once(self) -> int:
        tasks = self.store.claim_tasks(
            "feishu-main-dm", limit=1, lease_seconds=150, assigned_role_prefix="gateway.inbound"
        )
        for task in tasks:
            self._complete(task)
        return len(tasks)

    def _complete(self, task: GatewayTask) -> None:
        packet = task.envelope
        event = InboundEvent(
            str(packet["channel"]),
            str(packet["event_id"]),
            str(packet["actor_id"]),
            str(packet["conversation_id"]),
            str(packet["kind"]),
            packet["payload"],
            datetime.fromisoformat(str(packet["occurred_at"])),
        )
        if not self.accepts(event):
            self.store.complete_task(task.task_id, task.worker_id, task.fencing_token, success=False)
            return
        ok = True
        try:
            answer = self.answer(event, retry=task.fencing_token > 1)
        except Exception:
            ok = False
            answer = "暂时无法从当前模拟系统取得可核验的答复。请稍后重试。"
        notification = OutboundNotification(
            "feishu",
            self.conversation_id,
            "INFO",
            answer,
            "feishu-main:reply:" + str(task.task_id),
        )
        self.store.complete_task(
            task.task_id, task.worker_id, task.fencing_token, success=ok, notification=notification
        )
