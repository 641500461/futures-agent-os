"""Grok inbox application handler; commands remain intents for existing owners."""

from __future__ import annotations
import json
from datetime import UTC, datetime
from typing import Any, Mapping
from sqlalchemy import Connection, text
from .durable import GatewayTask
from .grok_pull import GrokPullBridge
from .grok_sources import resolve, report, digest, normalized
from .contracts import OutboundNotification
from .operator_commands import GatewayInboundWorker
from futures_agent_os.adapters.grok_operator import OperatorPort


class GrokInboundHandler:
    def __init__(self, bridge: GrokPullBridge) -> None:
        self.bridge = bridge

    def handle(self, envelope: Mapping[str, Any]) -> OutboundNotification:
        with self.bridge.engine.begin() as c:
            return self.handle_in_connection(c, envelope)

    def handle_in_connection(self, c: Connection, envelope: Mapping[str, Any]) -> OutboundNotification:
        binding = self.bridge.binding
        if (
            envelope["channel"] != "grok"
            or envelope["conversation_id"] != binding.conversation_id
            or envelope.get("target_ref") != "grok-scope:" + binding.key
            or envelope["actor_id"] != binding.actor_id
        ):
            raise ValueError("inbox scope mismatch")
        kind, payload = envelope["kind"], envelope["payload"]
        if kind == "WHY":
            if set(payload) - {"source_ref", "text"} or not isinstance(payload.get("source_ref"), str):
                raise ValueError("WHY requires one exact source reference")
            result = resolve(c, binding, payload["source_ref"])
        elif kind == "REPORT":
            if set(payload) - {"trading_date", "text"} or not isinstance(payload.get("trading_date"), str):
                raise ValueError("REPORT requires exact exchange trading_date")
            result = report(c, binding, trading_date=payload["trading_date"])
        elif kind in {"PAUSE", "RESUME"}:
            if set(payload) - {"text", "user_authorized"} or payload.get("user_authorized") is not True:
                raise ValueError("controls require an explicit user-authorized command")
            account = c.execute(
                text("SELECT account_id FROM fao.grok_simulation_account WHERE account_id::text=:account"),
                {"account": binding.account_id},
            ).scalar_one_or_none()
            if account is None:
                result = {"status": "NOT_AVAILABLE", "reason": "CANONICAL_ACCOUNT_NOT_IN_SCOPE"}
            else:
                request = "arch006:" + binding.key[:20] + ":" + digest(envelope["event_id"])[:32]
                recorded = OperatorPort().submit(c, kind.lower(), request, {}, now=datetime.now(UTC))
                result = {
                    "status": "INTENT_RECORDED",
                    "request_id": request,
                    "task_id": recorded["result"]["task_id"],
                    "boundary": "PENDING_IS_NOT_SUCCESS_EXISTING_OWNER_MUST_PROCESS",
                }
        elif kind == "STATUS":
            account = (
                c.execute(
                    text(
                        "SELECT account_id,cash,realized_pnl,fees FROM fao.grok_simulation_account WHERE account_id::text=:account"
                    ),
                    {"account": binding.account_id},
                )
                .mappings()
                .one_or_none()
            )
            result = {
                "status": "READ_ONLY",
                "account": normalized(dict(account)) if account else None,
                "real_order_routing": False,
                "controls": "explicit PAUSE/RESUME intents only",
            }
        else:
            result = {
                "status": "DEFER",
                "reason": "BOUNDED_QUESTION_REQUIRES_EXACT_SOURCE_REF_OR_TRADING_DATE",
                "text": str(payload.get("text", ""))[:1000],
            }
        body = {
            "schema": "arch006.grok-reply.v1",
            "binding_key": binding.key,
            "bot_id": binding.bot_id,
            "account_id": binding.account_id,
            "decision_scope": binding.decision_scope,
            "evidence_scope": binding.evidence_scope,
            "in_reply_to": envelope["event_id"],
            "kind": kind,
            "result": result,
        }
        return OutboundNotification(
            "grok",
            binding.conversation_id,
            "ACTION_REQUIRED" if kind in {"PAUSE", "RESUME"} else "INFO",
            "futures-agent-os 模拟 | "
            + binding.evidence_scope
            + " | "
            + kind
            + " | "
            + json.dumps(normalized(result), ensure_ascii=False),
            "arch006:reply:" + binding.key + ":" + envelope["event_id"],
            body,
        )


class GrokInboundWorker(GatewayInboundWorker):
    """Scope-specific claim using existing task lease/fencing/completion APIs."""

    def __init__(self, bridge: GrokPullBridge) -> None:
        super().__init__(bridge.store, GrokInboundHandler(bridge), "grok-inbound:" + bridge.binding.key[:20])
        self.bridge = bridge

    def run_once(self, *, limit: int = 10) -> int:
        role = "gateway.grok." + self.bridge.binding.key[:24]
        with self.bridge.engine.begin() as c:
            c.execute(
                text("""UPDATE fao.agent_task SET assigned_role_id=:role WHERE
                assigned_role_id='gateway.inbound' AND envelope->>'channel'='grok'
                AND envelope->>'target_ref'=:target AND task_state IN ('QUEUED','RETRY')"""),
                {"role": role, "target": "grok-scope:" + self.bridge.binding.key},
            )
            c.execute(
                text("""UPDATE fao.agent_task t SET task_state='QUEUED'
                WHERE assigned_role_id=:role AND task_state='RUNNING' AND EXISTS(
                    SELECT 1 FROM fao.task_lease l WHERE l.task_id=t.task_id AND l.lease_expires_at<=clock_timestamp())"""),
                {"role": role},
            )
        # Retain fencing token on worker restart and skip other channels/scopes.
        tasks = self.store.claim_tasks(self.worker_id, limit=limit, assigned_role_prefix=role)
        for task in tasks:
            self._handle_task(task)
        return len(tasks)

    def _handle_task(self, task: GatewayTask) -> None:
        """Freeze reply and queued owner intent with completion in one transaction."""
        with self.bridge.engine.begin() as c:
            lease = c.execute(
                text("""SELECT t.task_state FROM fao.agent_task t JOIN fao.task_lease l USING(task_id)
                WHERE t.task_id=:task AND l.worker_id=:worker AND l.fencing_token=:token
                AND l.lease_expires_at>clock_timestamp() FOR UPDATE OF t,l"""),
                {"task": task.task_id, "worker": task.worker_id, "token": task.fencing_token},
            ).scalar_one_or_none()
            if lease != "RUNNING":
                return
            success = True
            try:
                with c.begin_nested():
                    notification = GrokInboundHandler(self.bridge).handle_in_connection(c, task.envelope)
            except (ValueError, TypeError, KeyError) as error:
                success = False
                notification = OutboundNotification(
                    "grok",
                    self.bridge.binding.conversation_id,
                    "ACTION_REQUIRED",
                    "futures-agent-os 模拟 | "
                    + self.bridge.binding.evidence_scope
                    + " | 请求未执行；请提供受支持的明确来源/命令 | "
                    + type(error).__name__,
                    "arch006:reply:" + self.bridge.binding.key + ":" + str(task.envelope["event_id"]),
                    {
                        "schema": "arch006.grok-reply.v1",
                        "binding_key": self.bridge.binding.key,
                        "account_id": self.bridge.binding.account_id,
                        "decision_scope": self.bridge.binding.decision_scope,
                        "evidence_scope": self.bridge.binding.evidence_scope,
                        "bot_id": self.bridge.binding.bot_id,
                        "in_reply_to": task.envelope["event_id"],
                        "result": {"status": "REJECTED", "reason": "INVALID_BOUNDED_REQUEST"},
                    },
                )
            self.store.enqueue_notification(notification, connection=c)
            changed = c.execute(
                text("""UPDATE fao.agent_task t SET task_state=:state,completed_at=clock_timestamp()
                WHERE task_id=:task AND EXISTS(SELECT 1 FROM fao.task_lease l
                WHERE l.task_id=t.task_id AND l.worker_id=:worker AND l.fencing_token=:token
                AND l.lease_expires_at>clock_timestamp())"""),
                {
                    "task": task.task_id,
                    "worker": task.worker_id,
                    "token": task.fencing_token,
                    "state": "COMPLETED" if success else "FAILED",
                },
            ).rowcount
            if changed != 1:
                raise ValueError("STALE_GROK_INBOUND_LEASE")
            c.execute(
                text("DELETE FROM fao.task_lease WHERE task_id=:task AND fencing_token=:token"),
                {"task": task.task_id, "token": task.fencing_token},
            )
            c.execute(
                text("UPDATE fao.inbox SET processing_state=:state WHERE task_id=:task"),
                {"state": "COMPLETED" if success else "FAILED", "task": task.task_id},
            )
