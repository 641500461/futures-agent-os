"""Bounded specialist output port for the ARCH004 complete-plan phase.

ARCH003's research candidates are not reviewed execution plans. Strategy/Main
must emit arch-full-trade-intent/1 and separate specialists must review its
entire economic subject. This port records provenance and fail-closed results;
it cannot grant any simulation authority or mutate business facts.
"""

from __future__ import annotations
import json
from typing import Any
from sqlalchemy import Connection, text
from futures_agent_os.decision.full_trade_intent import FullTradeIntent
from futures_agent_os.shared_kernel import RecordedAt, canonical_sha256

REVIEW_SCHEMA = "arch-full-plan-review/1"
ROLES = ("pre_trade_critic", "portfolio", "risk")


def record_full_plan_review(connection: Connection, *, artifact_ref: str, content: dict[str, Any]) -> None:
    expected = {
        "schema_version",
        "role",
        "subject_sha256",
        "plan_sha256",
        "verdict",
        "severity",
        "unresolved",
        "source_refs",
        "producer_run_ref",
        "model",
        "effort",
        "prompt_version",
        "created_at",
        "expires_at",
    }
    if not isinstance(content, dict) or set(content) != expected or content["schema_version"] != REVIEW_SCHEMA:
        raise ValueError("full plan review has an unsupported schema")
    if content["role"] not in ROLES or content["verdict"] not in {"PASS", "REVISE", "REJECT", "DEFER"}:
        raise ValueError("full plan review has an unsupported role or verdict")
    for key in ("subject_sha256", "plan_sha256"):
        value = content[key]
        if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError("full plan review requires exact subject and plan hashes")
    if content["severity"] not in {"LOW", "MEDIUM", "HIGH"} or not isinstance(content["unresolved"], list):
        raise ValueError("full plan review requires severity and explicit unresolved findings")
    if not isinstance(content["source_refs"], list) or not content["source_refs"]:
        raise ValueError("review requires source facts")
    for value in (
        artifact_ref,
        *(content[key] for key in ("producer_run_ref", "model", "effort", "prompt_version")),
        *content["source_refs"],
    ):
        if not isinstance(value, str) or not value or any(c.isspace() for c in value):
            raise ValueError("review requires canonical artifact and runtime provenance")
    created, expires = RecordedAt.parse(content["created_at"]), RecordedAt.parse(content["expires_at"])
    if expires.value <= created.value:
        raise ValueError("review expiry must follow creation")
    digest = canonical_sha256(json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False))
    prior = connection.execute(
        text("SELECT content_sha256 FROM agent_shadow.full_plan_review WHERE artifact_ref=:ref"), {"ref": artifact_ref}
    ).scalar_one_or_none()
    if prior is not None:
        if prior != digest:
            raise ValueError("review artifact identity reused with different content")
        return
    connection.execute(
        text("""INSERT INTO agent_shadow.full_plan_review
        (artifact_ref,role,subject_sha256,plan_sha256,content,content_sha256,recorded_at,expires_at)
        VALUES (:ref,:role,:subject,:plan,CAST(:content AS jsonb),:digest,:created,:expires)"""),
        {
            "ref": artifact_ref,
            "role": content["role"],
            "subject": content["subject_sha256"],
            "plan": content["plan_sha256"],
            "content": json.dumps(content),
            "digest": digest,
            "created": created.value,
            "expires": expires.value,
        },
    )


def verify_stored_plan_reviews(connection: Connection, intent: FullTradeIntent, now: RecordedAt) -> bool:
    refs = (intent.critic_ref, intent.portfolio_ref, intent.risk_analysis_ref)
    if len(set(refs)) != 3:
        return False
    producers = set()
    for role, ref in zip(ROLES, refs, strict=True):
        row = (
            connection.execute(
                text("SELECT * FROM agent_shadow.full_plan_review WHERE artifact_ref=:ref"), {"ref": ref}
            )
            .mappings()
            .one_or_none()
        )
        if (
            row is None
            or row["role"] != role
            or row["subject_sha256"] != intent.review_subject
            or row["plan_sha256"] != intent.plan.plan_hash
        ):
            return False
        content = row["content"]
        if (
            row["content_sha256"]
            != canonical_sha256(json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False))
            or not row["recorded_at"] <= now.value < row["expires_at"]
        ):
            return False
        if content["verdict"] != "PASS" or content["severity"] == "HIGH" or content["unresolved"]:
            return False
        if not set(intent.plan.evidence_refs).issubset(set(content["source_refs"])):
            return False
        producers.add(content["producer_run_ref"])
    return len(producers) == 3
