"""Stable account/scope decision producer ownership, never trading authority.

Every mutation takes the same control -> account lock order as simulation.
Mandate/mode/qualification/risk still independently gate a permitted producer.
"""

from __future__ import annotations
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID
from sqlalchemy import Connection, text


def normalized(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


LEGACY_PRODUCER = "legacy-grok-bot"
INTERNAL_PRODUCER = "internal-main"


def available(c: Connection) -> bool:
    return bool(c.execute(text("SELECT to_regclass('fao.arch_producer_binding') IS NOT NULL")).scalar_one())


def lock_account(c: Connection, account_id: UUID) -> None:
    c.execute(text("SELECT singleton FROM fao.grok_operator_control WHERE singleton FOR UPDATE"))
    row = c.execute(
        text("SELECT account_id FROM fao.grok_simulation_account WHERE account_id=:id FOR UPDATE"), {"id": account_id}
    ).scalar_one_or_none()
    if row is None:
        raise ValueError("PRODUCER_ACCOUNT_ABSENT")


def binding_for_strategy(c: Connection, account_id: UUID, strategy_ref: str) -> dict[str, Any] | None:
    if not available(c):
        return None
    row = (
        c.execute(
            text("""SELECT b.* FROM fao.arch_producer_binding b JOIN fao.arch_producer_strategy s
        USING(account_id,decision_scope) WHERE b.account_id=:id AND s.strategy_ref=:strategy"""),
            {"id": account_id, "strategy": strategy_ref},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else dict(row)


def claim_for_strategy(c: Connection, account_id: UUID, strategy_ref: str) -> dict[str, Any] | None:
    binding = binding_for_strategy(c, account_id, strategy_ref)
    if binding is None:
        return None
    return {
        key: str(binding[key]) if key == "account_id" else binding[key]
        for key in ("account_id", "decision_scope", "producer_id", "config_version", "generation")
    }


def require_producer(
    c: Connection, account_id: UUID, strategy_ref: str, claim: dict[str, Any] | None, *, route: str
) -> None:
    """Call under the canonical account lock immediately before new owner effects."""
    binding = binding_for_strategy(c, account_id, strategy_ref)
    if binding is None:
        installed = (
            available(c)
            and c.execute(
                text("SELECT EXISTS(SELECT 1 FROM fao.arch_producer_binding WHERE account_id=:id)"), {"id": account_id}
            ).scalar_one()
        )
        if installed:
            raise ValueError("PRODUCER_SCOPE_UNBOUND")
        if claim is not None:
            raise ValueError("PRODUCER_BINDING_ABSENT")
        return  # Pre-cutover compatibility; no producer was installed for this exact strategy.
    expected = claim_for_strategy(c, account_id, strategy_ref)
    if claim != expected or binding["producer_id"] != route:
        raise ValueError("PRODUCER_FENCE_STALE")
    control = (
        c.execute(text("SELECT paused,stop_token FROM fao.grok_operator_control WHERE singleton"))
        .mappings()
        .one_or_none()
    )
    if control is None or control["paused"] or control["stop_token"] is not None:
        raise ValueError("PRODUCER_NEW_OPEN_PAUSED")
    if binding["state"] != "ACTIVE":
        raise ValueError("PRODUCER_NEW_OPEN_PAUSED")


def legacy_research_enabled(c: Connection) -> bool:
    if not available(c):
        return True
    return not bool(
        c.execute(
            text("""SELECT EXISTS(SELECT 1 FROM fao.arch_producer_binding
        WHERE producer_id<>:legacy OR state<>'ACTIVE')"""),
            {"legacy": LEGACY_PRODUCER},
        ).scalar_one()
    )


def transition(
    c: Connection,
    *,
    account_id: UUID,
    decision_scope: str,
    strategies: tuple[str, ...],
    expected_generation: int,
    producer_id: str,
    config_version: str,
    state: str,
    evidence_ref: str,
    revoke_legacy: bool = True,
) -> dict[str, Any]:
    """Atomic CAS, ABA-safe across config versions. Historical business facts untouched."""
    if producer_id not in {LEGACY_PRODUCER, INTERNAL_PRODUCER} or state not in {"ACTIVE", "SHADOW", "PAUSED_NEW_OPEN"}:
        raise ValueError("invalid producer transition")
    if (
        not strategies
        or len(set(strategies)) != len(strategies)
        or any(
            not v or any(ch.isspace() for ch in v) for v in (decision_scope, config_version, evidence_ref, *strategies)
        )
    ):
        raise ValueError("producer transition requires exact nonempty scope/config/evidence/strategies")
    lock_account(c, account_id)
    previous = (
        c.execute(
            text("SELECT * FROM fao.arch_producer_binding WHERE account_id=:id AND decision_scope=:scope FOR UPDATE"),
            {"id": account_id, "scope": decision_scope},
        )
        .mappings()
        .one_or_none()
    )
    generation = 0 if previous is None else previous["generation"]
    if generation != expected_generation:
        raise ValueError("PRODUCER_TRANSITION_CONFLICT")
    # Returning to legacy never happens by rollback; explicit paused transfer only.
    if (
        previous is not None
        and previous["producer_id"] != LEGACY_PRODUCER
        and producer_id == LEGACY_PRODUCER
        and state == "ACTIVE"
    ):
        raise ValueError("LEGACY_REACTIVATION_REQUIRES_SEPARATE_EXCLUSIVITY_PROOF")
    old_strategies = tuple(
        c.execute(
            text(
                "SELECT strategy_ref FROM fao.arch_producer_strategy WHERE account_id=:id AND decision_scope=:scope ORDER BY strategy_ref"
            ),
            {"id": account_id, "scope": decision_scope},
        ).scalars()
    )
    if previous is not None and set(old_strategies) != set(strategies):
        raise ValueError("PRODUCER_SCOPE_EXPANSION_REQUIRES_SEPARATE_AUTHORIZATION")
    new_generation = generation + 1
    now = datetime.now(UTC)
    c.execute(
        text("""INSERT INTO fao.arch_producer_binding
        VALUES(:id,:scope,:producer,:config,:generation,:state,:evidence,:now)
        ON CONFLICT(account_id,decision_scope) DO UPDATE SET producer_id=EXCLUDED.producer_id,
            config_version=EXCLUDED.config_version,generation=EXCLUDED.generation,state=EXCLUDED.state,
            evidence_ref=EXCLUDED.evidence_ref,updated_at=EXCLUDED.updated_at"""),
        {
            "id": account_id,
            "scope": decision_scope,
            "producer": producer_id,
            "config": config_version,
            "generation": new_generation,
            "state": state,
            "evidence": evidence_ref,
            "now": now,
        },
    )
    for strategy in strategies:
        conflict = c.execute(
            text(
                "SELECT decision_scope FROM fao.arch_producer_strategy WHERE account_id=:id AND strategy_ref=:strategy"
            ),
            {"id": account_id, "strategy": strategy},
        ).scalar_one_or_none()
        if conflict is not None and conflict != decision_scope:
            raise ValueError("STRATEGY_ALREADY_BOUND_TO_OTHER_DECISION_SCOPE")
        c.execute(
            text("INSERT INTO fao.arch_producer_strategy VALUES(:id,:strategy,:scope) ON CONFLICT DO NOTHING"),
            {"id": account_id, "strategy": strategy, "scope": decision_scope},
        )
    # Pending OPENs from the old generation must never fill after a handoff.
    cancelled = c.execute(
        text("""UPDATE fao.grok_simulation_order SET status='CANCELLED',cancel_reason='PRODUCER_GENERATION_CHANGED'
        WHERE account_id=:id AND source_ref='local-simulation:grok-002' AND status IN ('WORKING','PARTIALLY_FILLED')
        AND (producer_claim->>'decision_scope'=:scope OR producer_claim IS NULL)"""),
        {"id": account_id, "scope": decision_scope},
    ).rowcount
    transferred = 0
    if revoke_legacy and producer_id != LEGACY_PRODUCER:
        works = (
            c.execute(text("SELECT * FROM fao.grok_operator_work WHERE status IN ('PENDING','CLAIMED') FOR UPDATE"))
            .mappings()
            .all()
        )
        for row in works:
            disposition = "RESEARCH_REVOKED" if row["kind"] == "RESEARCH_CONTEXT" else "PRESERVED_DELIVERY_PENDING"
            c.execute(
                text("""INSERT INTO fao.arch_legacy_work_transfer
                VALUES(:work,:account,:scope,:generation,:disposition,CAST(:snapshot AS jsonb),:now)
                ON CONFLICT(work_id) DO NOTHING"""),
                {
                    "work": row["work_id"],
                    "account": account_id,
                    "scope": decision_scope,
                    "generation": new_generation,
                    "disposition": disposition,
                    "snapshot": json.dumps(normalized(dict(row))),
                    "now": now,
                },
            )
            if row["kind"] == "RESEARCH_CONTEXT":
                c.execute(
                    text("""UPDATE fao.grok_operator_work SET status='EXPIRED',lease_until=NULL,claim_request_id=NULL,
                    outcome=CAST(:outcome AS jsonb),updated_at=:now WHERE work_id=:work"""),
                    {
                        "work": row["work_id"],
                        "now": now,
                        "outcome": json.dumps({"reason": "PRODUCER_FENCE_REVOKED", "generation": new_generation}),
                    },
                )
            transferred += 1
    if state == "PAUSED_NEW_OPEN":
        c.execute(
            text(
                "UPDATE fao.grok_operator_control SET paused=true,updated_at=:now,request_id='arch007:pause-new-open' WHERE singleton"
            ),
            {"now": now},
        )
    result = {
        "account_id": str(account_id),
        "decision_scope": decision_scope,
        "producer_id": producer_id,
        "config_version": config_version,
        "generation": new_generation,
        "state": state,
        "cancelled_open_orders": cancelled,
        "legacy_work_indexed": transferred,
        "evidence_ref": evidence_ref,
    }
    c.execute(
        text("INSERT INTO fao.arch_producer_history VALUES(:id,:scope,:generation,CAST(:content AS jsonb),:now)"),
        {
            "id": account_id,
            "scope": decision_scope,
            "generation": new_generation,
            "content": json.dumps(result),
            "now": now,
        },
    )
    return result


def require_installed_config(c: Connection, account_id: str, decision_scope: str, config_version: str) -> None:
    row = (
        c.execute(
            text(
                "SELECT producer_id,config_version FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope"
            ),
            {"account": account_id.removeprefix("simulation_account_"), "scope": decision_scope},
        )
        .mappings()
        .one_or_none()
    )
    if row is None or row["producer_id"] != INTERNAL_PRODUCER or row["config_version"] != config_version:
        raise ValueError("EXACT_INSTALLED_INTERNAL_CONFIG_REQUIRED")
