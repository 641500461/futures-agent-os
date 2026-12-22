"""Delivery-only Grok local pull bridge, reusing durable gateway transport.

Business producers never call this worker. Missing Bot polling leaves durable
RECORDED facts; pulling is ATTEMPTED, and only a fenced exact-content Bot read
confirmation can create SENT. No provider ACK or human read receipt is claimed.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, text

from .contracts import InboundEvent
from .durable import PostgresGatewayStore, IdentityMapping
from futures_agent_os.learning_review.arch_learning import normalized
import hashlib
import json


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            normalized(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class GrokBinding:
    account_id: str
    decision_scope: str
    strategies: tuple[str, ...]
    conversation_id: str
    actor_id: str = "user:operator"
    bot_id: str = "8315d4a6-5a65-4035-9b0b-80bde801988f"
    evidence_scope: str = "ISOLATED_SYNTHETIC_AND_HISTORICAL_RESEARCH"

    def __post_init__(self) -> None:
        for value in (
            self.account_id,
            self.decision_scope,
            self.conversation_id,
            self.actor_id,
            self.bot_id,
            *self.strategies,
        ):
            if not isinstance(value, str) or not value or any(c.isspace() for c in value):
                raise ValueError("channel binding requires exact canonical account/scope/strategies/conversation")
        if not self.strategies or len(set(self.strategies)) != len(self.strategies):
            raise ValueError("channel binding requires explicit distinct strategies")
        object.__setattr__(self, "account_id", self.account_id.removeprefix("simulation_account_"))

    @property
    def key(self) -> str:
        return digest(
            {
                "account": self.account_id,
                "scope": self.decision_scope,
                "strategies": self.strategies,
                "conversation": self.conversation_id,
                "actor": self.actor_id,
                "bot_id": self.bot_id,
            }
        )


class GrokPullBridge:
    def __init__(self, engine: Engine, binding: GrokBinding, *, installed_config_version: str | None = None) -> None:
        isolated = bool(engine.url.database and engine.url.database.startswith(("fao_arch006_", "fao_arch007_shadow_")))
        if installed_config_version is not None:
            from futures_agent_os.decision.producer_fence import require_installed_config

            with engine.connect() as c:
                require_installed_config(c, binding.account_id, binding.decision_scope, installed_config_version)
            # This is channel deployment context, never a rewrite of source facts
            # or previously recorded payloads. evidence_scope is excluded from key.
            binding = replace(binding, evidence_scope="INSTALLED_LOCAL_RESEARCH_AND_SIMULATION")
        elif not isolated:
            raise ValueError("channel requires isolated DB or exact installed internal producer config")
        self.engine, self.binding = engine, binding
        self.store = PostgresGatewayStore(engine, require_identity_mapping=True)

    def register(self) -> None:
        self.store.register_mapping(
            IdentityMapping(
                "grok",
                self.binding.actor_id,
                self.binding.conversation_id,
                "user:operator",
                "grok-scope:" + self.binding.key,
            )
        )

    def ingest(self, *, event_id: str, kind: str, payload: dict[str, Any], occurred_at: datetime) -> dict[str, Any]:
        if kind not in {"WHY", "REPORT", "PAUSE", "RESUME", "STATUS", "QUESTION"}:
            raise ValueError("unsupported bounded Grok inbox action")
        event = InboundEvent(
            "grok", event_id, self.binding.actor_id, self.binding.conversation_id, kind, payload, occurred_at
        )
        result = self.store.ingest(event)
        return {
            "accepted": result.accepted,
            "duplicate": result.duplicate,
            "task_id": str(result.task_id),
            "inbox_id": str(result.inbox_id),
            "status": "QUEUED",
        }

    def pull(
        self, *, worker_id: str, limit: int = 10, lease_seconds: int = 60, resume: bool = False
    ) -> list[dict[str, Any]]:
        if not worker_id or not 1 <= limit <= 100 or not 1 <= lease_seconds <= 300:
            raise ValueError("invalid bounded poll budget")
        now = datetime.now(UTC)
        with self.engine.begin() as c:
            if resume:
                rows = (
                    c.execute(
                        text("""SELECT * FROM fao.outbox WHERE channel='grok' AND conversation_id=:conversation
                    AND payload->'payload'->>'binding_key'=:binding AND delivery_state='IN_FLIGHT'
                    AND lease_owner=:worker AND lease_expires_at>clock_timestamp()
                    ORDER BY created_at,outbox_id LIMIT :limit"""),
                        {
                            "conversation": self.binding.conversation_id,
                            "binding": self.binding.key,
                            "worker": worker_id,
                            "limit": limit,
                        },
                    )
                    .mappings()
                    .all()
                )
            else:
                rows = (
                    c.execute(
                        text("""WITH candidates AS (
                    SELECT outbox_id FROM fao.outbox WHERE channel='grok' AND conversation_id=:conversation
                      AND payload->'payload'->>'binding_key'=:binding
                      AND delivery_state IN ('PENDING','RETRY','IN_FLIGHT') AND available_at<=:now
                      AND (lease_expires_at IS NULL OR lease_expires_at<=:now)
                    ORDER BY CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'RISK' THEN 1 WHEN 'ACTION_REQUIRED' THEN 2
                        WHEN 'TRADE' THEN 3 ELSE 4 END,created_at,outbox_id
                    FOR UPDATE SKIP LOCKED LIMIT :limit)
                    UPDATE fao.outbox o SET delivery_state='IN_FLIGHT',delivery_attempts=delivery_attempts+1,
                        lease_owner=:worker,lease_expires_at=:until,last_attempt_at=:now
                    FROM candidates x WHERE x.outbox_id=o.outbox_id RETURNING o.*"""),
                        {
                            "conversation": self.binding.conversation_id,
                            "binding": self.binding.key,
                            "now": now,
                            "limit": limit,
                            "worker": worker_id,
                            "until": now + timedelta(seconds=lease_seconds),
                        },
                    )
                    .mappings()
                    .all()
                )
            result = []
            for row in rows:
                if not resume:
                    c.execute(
                        text("""UPDATE fao.outbox_delivery_attempt SET attempt_state='LOST_LEASE',finished_at=:now
                        WHERE outbox_id=:id AND attempt_number<:attempt AND attempt_state='IN_FLIGHT'"""),
                        {"id": row["outbox_id"], "attempt": row["delivery_attempts"], "now": now},
                    )
                    c.execute(
                        text("""INSERT INTO fao.outbox_delivery_attempt
                        (attempt_id,outbox_id,attempt_number,worker_id,attempt_state,started_at)
                        VALUES (:id,:outbox,:attempt,:worker,'IN_FLIGHT',:now)"""),
                        {
                            "id": uuid4(),
                            "outbox": row["outbox_id"],
                            "attempt": row["delivery_attempts"],
                            "worker": worker_id,
                            "now": now,
                        },
                    )
                result.append(
                    {
                        "outbox_id": str(row["outbox_id"]),
                        "attempt_number": row["delivery_attempts"],
                        "content_sha256": row["payload_sha256"],
                        "worker_id": worker_id,
                        "delivery_level": "ATTEMPTED",
                        "lease_expires_at": row["lease_expires_at"].isoformat(),
                        "severity": row["severity"],
                        "notification": compact_notification(row["payload"]),
                        "created_at": row["created_at"].isoformat(),
                        "confirmation_scope": "COMPACT_NOTIFICATION_MANIFEST_AND_LINKED_SOURCE_HASH",
                    }
                )
            result.sort(
                key=lambda r: (
                    {"CRITICAL": 0, "RISK": 1, "ACTION_REQUIRED": 2, "TRADE": 3, "INFO": 4}[r["severity"]],
                    r["created_at"],
                    r["outbox_id"],
                )
            )
            return normalized(result)

    def acknowledge(
        self, *, outbox_id: UUID, attempt_number: int, worker_id: str, content_sha256: str, receipt_ref: str
    ) -> bool:
        """receipt_ref identifies the Bot read confirmation, never a human read."""
        if not receipt_ref or any(c.isspace() for c in receipt_ref):
            raise ValueError("Bot confirmation requires a concrete receipt reference")
        with self.engine.begin() as c:
            row = (
                c.execute(text("SELECT * FROM fao.outbox WHERE outbox_id=:id FOR UPDATE"), {"id": outbox_id})
                .mappings()
                .one_or_none()
            )
            if (
                row is None
                or row["channel"] != "grok"
                or row["conversation_id"] != self.binding.conversation_id
                or row["payload"].get("payload", {}).get("binding_key") != self.binding.key
                or row["payload_sha256"] != content_sha256
            ):
                return False
            prior = (
                c.execute(text("SELECT * FROM fao.grok_channel_receipt WHERE outbox_id=:id"), {"id": outbox_id})
                .mappings()
                .one_or_none()
            )
            if prior is not None:
                return (
                    prior["attempt_number"] == attempt_number
                    and prior["worker_id"] == worker_id
                    and prior["content_sha256"] == content_sha256
                    and prior["receipt_ref"] == receipt_ref
                )
            if (
                row["delivery_state"] != "IN_FLIGHT"
                or row["delivery_attempts"] != attempt_number
                or row["lease_owner"] != worker_id
                or row["lease_expires_at"] <= datetime.now(UTC)
            ):
                return False
            c.execute(
                text("""INSERT INTO fao.grok_channel_receipt
                VALUES(:id,:attempt,:worker,:sha,:receipt,'SENT',clock_timestamp())"""),
                {
                    "id": outbox_id,
                    "attempt": attempt_number,
                    "worker": worker_id,
                    "sha": content_sha256,
                    "receipt": receipt_ref,
                },
            )
            c.execute(
                text("""UPDATE fao.outbox SET delivery_state='DELIVERED',delivered_at=clock_timestamp(),
                lease_owner=NULL,lease_expires_at=NULL WHERE outbox_id=:id"""),
                {"id": outbox_id},
            )
            c.execute(
                text("""UPDATE fao.outbox_delivery_attempt SET attempt_state='DELIVERED',finished_at=clock_timestamp()
                WHERE outbox_id=:id AND attempt_number=:attempt AND worker_id=:worker"""),
                {"id": outbox_id, "attempt": attempt_number, "worker": worker_id},
            )
            return True

    def status(self) -> list[dict[str, Any]]:
        with self.engine.connect() as c:
            rows = c.execute(
                text("""SELECT o.outbox_id,o.payload_sha256,o.severity,o.delivery_state,o.delivery_attempts,
                o.payload,r.delivery_level,r.receipt_ref FROM fao.outbox o LEFT JOIN fao.grok_channel_receipt r USING(outbox_id)
                WHERE o.channel='grok' AND o.conversation_id=:conversation AND o.payload->'payload'->>'binding_key'=:key
                ORDER BY o.created_at,o.outbox_id LIMIT 200"""),
                {"conversation": self.binding.conversation_id, "key": self.binding.key},
            ).mappings()
            return normalized(
                [
                    {
                        **dict(row),
                        "delivery_level": row["delivery_level"]
                        or ("ATTEMPTED" if row["delivery_attempts"] else "RECORDED"),
                        "provider_ack": False,
                        "user_read": False,
                    }
                    for row in rows
                ]
            )


def compact_source(item: dict[str, Any]) -> dict[str, Any]:
    """User-facing sourced values; raw owner artifacts stay behind source_ref."""
    facts = item.get("facts", {})
    result = {
        key: item.get(key)
        for key in (
            "status",
            "source_ref",
            "kind",
            "source_sha256",
            "trading_date",
            "trading_date_status",
            "evidence_scope",
        )
        if key in item
    }
    if item.get("kind") == "PLAN_RESOLUTION":
        requested = facts.get("requested", {}).get("plan", {})
        resolved = facts.get("resolved") or {}

        def values(plan):
            return {
                "direction": plan.get("direction"),
                "quantity": plan.get("quantity"),
                "entry_price": plan.get("entry_price"),
                "stop_price": plan.get("protection", {}).get("stop_price"),
                "max_loss": plan.get("protection", {}).get("max_loss"),
            }

        result.update(
            outcome=facts.get("outcome"),
            reason=facts.get("reason"),
            requested=values(requested),
            resolved=values(resolved),
        )
    elif item.get("kind") in {"ENTRY_FILL", "EXIT_FILL"}:
        result.update(
            {
                key: facts.get(key)
                for key in ("fill_id", "order_id", "instrument", "direction", "quantity", "price", "fee", "fill_model")
            }
        )
        result["ledger_refs"] = [str(row["entry_id"]) for row in facts.get("ledger", [])]
    elif item.get("kind") == "MAIN_SUMMARY":
        result.update(decision=facts.get("decision"), summary=facts.get("summary"))
    elif item.get("kind") == "EXPERIMENT_RESULT":
        result.update(
            result_ref=facts.get("result_ref"),
            verdict=facts.get("assessment", {}).get("verdict"),
            binding=facts.get("frozen", {}).get("binding"),
            activation_allowed=False,
        )
    elif item.get("kind") == "RISK_REDUCTION":
        result.update(
            outcome=facts.get("outcome"),
            reason=facts.get("reason"),
            request=facts.get("request"),
            action=facts.get("action"),
        )
    elif item.get("kind") == "CONTROL_RESULT":
        result.update({key: facts.get(key) for key in ("request_id", "command", "status", "error_code", "result")})
    else:
        result["detail_available_by_exact_source_ref"] = True
    return normalized(result)


def compact_notification(payload: dict[str, Any]) -> dict[str, Any]:
    body = payload.get("payload") or {}
    result = {
        "evidence_scope": body.get("evidence_scope") or body.get("source", {}).get("evidence_scope"),
        "bot_id": body.get("bot_id"),
        "account_id": body.get("account_id"),
        "decision_scope": body.get("decision_scope"),
    }
    if "source" in body:
        result["source"] = compact_source(body["source"])
        result["text"] = payload.get("text", "")
    else:
        answer = body.get("result", {})
        result.update(kind=body.get("kind"), in_reply_to=body.get("in_reply_to"))
        if "facts" in answer and "kind" in answer:
            result["result"] = compact_source(answer)
        elif answer.get("schema") == "arch006.daily-report.v1":
            result["result"] = {
                key: answer.get(key)
                for key in ("schema", "trading_date", "no_trade_count", "source_refs", "details_may_be_truncated")
            }
        elif answer.get("schema") == "arch006.why.v1":
            result["result"] = answer
        else:
            result["result"] = answer
        result["text"] = "futures-agent-os 模拟 | " + str(result.get("kind") or payload.get("text", ""))
    return normalized(result)
