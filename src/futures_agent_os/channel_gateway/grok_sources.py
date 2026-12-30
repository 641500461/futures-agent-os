"""Read-only source projection of committed ARCH002/004/005 owner facts.

All notifications are scoped by explicit account + decision scope + governed
strategy mapping. Missing refs never fall back to another account or latest row.
"""

from __future__ import annotations
from typing import Any
from sqlalchemy import Connection, text
from .grok_pull import GrokBinding, digest
from .contracts import OutboundNotification
from .supervision import SupervisionCard
from .durable import PostgresGatewayStore
from futures_agent_os.learning_review.arch_learning import normalized


def sources(
    c: Connection,
    binding: GrokBinding,
    *,
    max_rows: int = 1000,
    only_ref: str | None = None,
    exclude: tuple[str, ...] = (),
    trading_date: str | None = None,
    include_no_trade: bool = True,
) -> list[dict[str, Any]]:
    params = {
        "account": binding.account_id,
        "typed_account": "simulation_account_" + binding.account_id,
        "scope": binding.decision_scope,
        "strategies": list(binding.strategies),
        "limit": max_rows,
        "only_ref": only_ref,
        "excluded": list(exclude),
        "day": trading_date,
        "include_no_trade": include_no_trade,
    }
    items = []

    def add(ref, kind, severity, row, day=None):
        facts = normalized(row)
        items.append(
            {
                "source_ref": ref,
                "kind": kind,
                "severity": severity,
                "trading_date": str(day) if day else None,
                "trading_date_status": "OWNER_RECORDED" if day else "UNKNOWN_NOT_INFERRED_FROM_NATURAL_DATE",
                "evidence_scope": binding.evidence_scope,
                "facts": facts,
                "source_sha256": digest(facts),
            }
        )

    if c.execute(text("SELECT to_regclass('fao.arch_legacy_work_transfer') IS NOT NULL")).scalar_one():
        for row in c.execute(
            text("""SELECT * FROM fao.arch_producer_history
        WHERE account_id::text=:account AND decision_scope=:scope AND CAST(:day AS text) IS NULL
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='producer-transition:'||account_id::text||':'||decision_scope||':'||generation::text)
        AND NOT ('producer-transition:'||account_id::text||':'||decision_scope||':'||generation::text=ANY(CAST(:excluded AS text[])))
        ORDER BY recorded_at,generation LIMIT :limit"""),
            params,
        ).mappings():
            severity = (
                "CRITICAL"
                if str(row["content"].get("evidence_ref", "")).startswith("internal-runtime:init-failed:")
                else "ACTION_REQUIRED"
            )
            add(
                "producer-transition:"
                + str(row["account_id"])
                + ":"
                + row["decision_scope"]
                + ":"
                + str(row["generation"]),
                "PRODUCER_TRANSITION",
                severity,
                dict(row),
            )
        for row in c.execute(
            text("""SELECT t.*,w.status AS current_work_status,w.outcome AS current_work_outcome
        FROM fao.arch_legacy_work_transfer t JOIN fao.grok_operator_work w USING(work_id)
        WHERE t.account_id::text=:account AND t.decision_scope=:scope
        AND t.disposition='PRESERVED_DELIVERY_PENDING'
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='legacy-work:'||t.work_id::text)
        AND (CAST(:day AS text) IS NULL OR t.source_snapshot->'payload'->>'trading_date'=CAST(:day AS text))
        AND NOT ('legacy-work:'||t.work_id::text=ANY(CAST(:excluded AS text[])))
        ORDER BY t.recorded_at,t.work_id LIMIT :limit"""),
            params,
        ).mappings():
            add(
                "legacy-work:" + str(row["work_id"]),
                "LEGACY_PENDING_REVIEW_REPORT",
                "INFO",
                dict(row),
                row["source_snapshot"].get("payload", {}).get("trading_date"),
            )
    for row in c.execute(
        text("""SELECT s.*,r.trigger_payload FROM agent_shadow.summary_outbox s
        JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id)
        WHERE r.trigger_payload->>'account_id' IN (:account,:typed_account)
        AND r.trigger_payload->>'decision_scope'=:scope
        AND (:include_no_trade OR s.decision<>'NO_TRADE')
        AND (CAST(:day AS text) IS NULL OR r.trigger_payload->>'trading_date'=CAST(:day AS text))
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='arch-summary:'||s.run_id::text)
        AND NOT ('arch-summary:'||s.run_id::text=ANY(CAST(:excluded AS text[]))) ORDER BY s.recorded_at,s.run_id LIMIT :limit"""),
        params,
    ).mappings():
        add(
            "arch-summary:" + str(row["run_id"]),
            "MAIN_SUMMARY",
            "INFO",
            dict(row),
            row["trigger_payload"].get("trading_date"),
        )
    for row in c.execute(
        text("""SELECT i.*,m.trading_date FROM fao.arch_trade_intent i
        LEFT JOIN fao.grok_simulation_market_event me ON me.snapshot_sha256=i.execution_facts->>'snapshot'
        LEFT JOIN fao.grok_simulation_equity_mark m ON m.snapshot_id=me.snapshot_id
        WHERE i.requested->'plan'->>'account_id' IN (:account,:typed_account)
        AND i.requested->'plan'->>'strategy_ref'=ANY(:strategies)
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='arch-intent:'||i.request_key)
        AND (CAST(:day AS text) IS NULL OR m.trading_date::text=CAST(:day AS text))
        AND NOT ('arch-intent:'||i.request_key=ANY(CAST(:excluded AS text[])))
        ORDER BY i.recorded_at,i.request_key LIMIT :limit"""),
        params,
    ).mappings():
        add(
            "arch-intent:" + row["request_key"],
            "PLAN_RESOLUTION",
            "TRADE" if row["outcome"] == "RESOLVED" else "ACTION_REQUIRED",
            dict(row),
            row["trading_date"],
        )
    for row in c.execute(
        text("""SELECT DISTINCT ON (f.fill_id) f.*,o.account_id,o.plan_id,o.request_key,
        o.source_ref AS order_source,m.trading_date,
        (SELECT coalesce(jsonb_agg(to_jsonb(l) ORDER BY l.entry_id), '[]'::jsonb) FROM fao.grok_simulation_ledger l WHERE l.fill_id=f.fill_id) AS ledger
        FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id)
        JOIN fao.arch_trade_intent i ON i.order_id IN (SELECT order_id FROM fao.grok_simulation_order WHERE plan_id=o.plan_id)
        LEFT JOIN fao.grok_simulation_equity_mark m ON m.snapshot_id=f.snapshot_id
        WHERE o.account_id::text=:account AND i.requested->'plan'->>'strategy_ref'=ANY(:strategies)
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='execution-fill:'||f.fill_id::text)
        AND (CAST(:day AS text) IS NULL OR m.trading_date::text=CAST(:day AS text))
        AND NOT ('execution-fill:'||f.fill_id::text=ANY(CAST(:excluded AS text[])))
        ORDER BY f.fill_id,i.recorded_at LIMIT :limit"""),
        params,
    ).mappings():
        add(
            "execution-fill:" + str(row["fill_id"]),
            "EXIT_FILL" if row["order_source"] == "local-simulation:protection" else "ENTRY_FILL",
            "TRADE",
            dict(row),
            row["trading_date"],
        )
    from futures_agent_os.shared_kernel import EntityId

    positions = {
        str(EntityId.deterministic("position_lot", str(EntityId("fill", row["fill_id"])))): str(row["fill_id"])
        for row in c.execute(
            text("""SELECT DISTINCT f.fill_id FROM fao.grok_simulation_fill f
            JOIN fao.grok_simulation_order o USING(order_id) JOIN fao.arch_trade_intent i USING(order_id)
            WHERE o.account_id::text=:account AND i.requested->'plan'->>'strategy_ref'=ANY(:strategies)
            AND o.source_ref='local-simulation:grok-002'"""),
            params,
        ).mappings()
    }
    if positions:
        for row in c.execute(
            text("""SELECT r.*,m.trading_date FROM fao.arch_risk_reduction r
            LEFT JOIN fao.grok_simulation_market_event me ON me.snapshot_sha256=r.action->>'snapshot'
            LEFT JOIN fao.grok_simulation_equity_mark m ON m.snapshot_id=me.snapshot_id
            WHERE r.request->>'position_id'=ANY(:positions)
            AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='arch-risk:'||r.request_key)
            AND (CAST(:day AS text) IS NULL OR m.trading_date::text=CAST(:day AS text))
        AND NOT ('arch-risk:'||r.request_key=ANY(CAST(:excluded AS text[]))) ORDER BY r.recorded_at,r.request_key LIMIT :limit"""),
            {
                "positions": list(positions),
                "limit": max_rows,
                "only_ref": only_ref,
                "excluded": list(exclude),
                "day": trading_date,
            },
        ).mappings():
            add(
                "arch-risk:" + row["request_key"],
                "RISK_REDUCTION",
                "RISK",
                {**dict(row), "source_entry_fill": positions[row["request"]["position_id"]]},
                row["trading_date"],
            )
    for row in c.execute(
        text("""SELECT e.*,f.frozen,f.frozen_sha256,r.result_ref,r.payload AS experiment,
        r.assessment,r.recorded_at AS result_recorded_at,m.trading_date
        FROM fao.arch_learning_episode e LEFT JOIN fao.arch_learning_freeze f USING(episode_key)
        LEFT JOIN fao.arch_learning_result r USING(episode_key)
        LEFT JOIN fao.grok_simulation_equity_mark m ON m.snapshot_id::text=e.source->'entry'->>'snapshot_id'
        WHERE e.account_id::text=:account AND e.source->>'strategy_ref'=ANY(:strategies)
        AND (f.frozen IS NULL OR f.frozen->'binding'->'scope'->>'decision_scope'=:scope)
        AND (CAST(:day AS text) IS NULL OR m.trading_date::text=CAST(:day AS text))
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text) IN ('arch-review:'||e.episode_key,'arch-learning:'||e.episode_key))
        AND (NOT ('arch-review:'||e.episode_key=ANY(CAST(:excluded AS text[]))) OR
             (r.result_ref IS NOT NULL AND NOT ('arch-learning:'||e.episode_key=ANY(CAST(:excluded AS text[])))))
        ORDER BY e.reviewed_at,e.episode_key LIMIT :limit"""),
        params,
    ).mappings():
        data = dict(row)
        # Review and experiment are different immutable source stages.
        add(
            "arch-review:" + row["episode_key"],
            "POST_TRADE_REVIEW",
            "INFO",
            {
                key: data[key]
                for key in (
                    "episode_key",
                    "account_id",
                    "instrument",
                    "source",
                    "source_sha256",
                    "review",
                    "reflection",
                    "reviewed_at",
                )
            },
            row["trading_date"],
        )
        if row["result_ref"]:
            add(
                "arch-learning:" + row["episode_key"],
                "EXPERIMENT_RESULT",
                "ACTION_REQUIRED",
                {
                    key: data[key]
                    for key in (
                        "episode_key",
                        "result_ref",
                        "frozen",
                        "frozen_sha256",
                        "experiment",
                        "assessment",
                        "result_recorded_at",
                    )
                },
                row["trading_date"],
            )
    for row in c.execute(
        text("""SELECT * FROM fao.grok_operator_command
        WHERE request_id LIKE :prefix AND status<>'PENDING' AND CAST(:day AS text) IS NULL
        AND (CAST(:only_ref AS text) IS NULL OR CAST(:only_ref AS text)='operator-result:'||request_id)
        AND NOT ('operator-result:'||request_id=ANY(CAST(:excluded AS text[]))) ORDER BY processed_at,request_id LIMIT :limit"""),
        {
            "prefix": "arch006:" + binding.key[:20] + ":%",
            "limit": max_rows,
            "only_ref": only_ref,
            "excluded": list(exclude),
            "day": trading_date,
        },
    ).mappings():
        add(
            "operator-result:" + row["request_id"],
            "CONTROL_RESULT",
            "INFO" if row["status"] == "COMPLETED" else "ACTION_REQUIRED",
            dict(row),
        )
    return [
        item
        for item in items
        if item["source_ref"] not in exclude and (only_ref is None or item["source_ref"] == only_ref)
    ]


def resolve(c: Connection, binding: GrokBinding, ref: str) -> dict[str, Any]:
    if ref.startswith("outbox:"):
        # References remain scoped even after source retention or later revisions.
        row = (
            c.execute(
                text("""SELECT payload FROM fao.outbox WHERE outbox_id::text=:id
            AND channel='grok' AND conversation_id=:conversation AND payload->'payload'->>'binding_key'=:key"""),
                {"id": ref.removeprefix("outbox:"), "conversation": binding.conversation_id, "key": binding.key},
            )
            .mappings()
            .one_or_none()
        )
        if row is not None:
            return {
                "status": "FOUND",
                "source_ref": ref,
                "facts": row["payload"],
                "evidence_scope": binding.evidence_scope,
            }
    else:
        match = next((item for item in sources(c, binding, only_ref=ref) if item["source_ref"] == ref), None)
        if match is not None:
            return {"status": "FOUND", **match}
    return {
        "status": "NOT_FOUND",
        "source_ref": ref,
        "reason": "MISSING_OR_OUT_OF_SCOPE",
        "evidence_scope": binding.evidence_scope,
    }


def enqueue_source(c: Connection, store: PostgresGatewayStore, binding: GrokBinding, item: dict[str, Any]) -> bool:
    ref = item["source_ref"]
    card = SupervisionCard(
        "arch006:" + binding.key + ":" + ref,
        "futures-agent-os 模拟 | " + item["kind"],
        item["severity"],
        (ref, "sha256:" + item["source_sha256"]),
    )
    payload = {
        "schema": "arch006.grok-source.v1",
        "binding_key": binding.key,
        "account_id": binding.account_id,
        "decision_scope": binding.decision_scope,
        "bot_id": binding.bot_id,
        "source": item,
        "supervision_card": card.render_payload(),
        "delivery_boundary": "PULL_ONLY_BOT_CONFIRMATION_MAX_SENT",
        "provider_ack_supported": False,
        "user_read_supported": False,
    }
    return store.enqueue_notification(
        OutboundNotification(
            "grok",
            binding.conversation_id,
            item["severity"],
            card.title
            + " | "
            + binding.evidence_scope
            + " | source_ref="
            + ref
            + " | trading_date="
            + str(item["trading_date"]),
            card.card_id,
            payload,
        ),
        connection=c,
    )


def sync(c: Connection, store: PostgresGatewayStore, binding: GrokBinding) -> int:
    count = 0
    excluded = tuple(
        c.execute(
            text("""SELECT payload->'payload'->'source'->>'source_ref' FROM fao.outbox
        WHERE channel='grok' AND conversation_id=:conversation AND payload->'payload'->>'binding_key'=:key
        AND payload->'payload'->'source'->>'source_ref' IS NOT NULL"""),
            {"conversation": binding.conversation_id, "key": binding.key},
        ).scalars()
    )
    for item in sources(c, binding, exclude=excluded, include_no_trade=False):
        if item["kind"] == "MAIN_SUMMARY" and item["facts"]["decision"] == "NO_TRADE":
            continue  # routine abstentions are included in explicit daily reports only.
        count += int(enqueue_source(c, store, binding, item))
    return count


def report(c: Connection, binding: GrokBinding, *, trading_date: str) -> dict[str, Any]:
    from datetime import date

    if date.fromisoformat(trading_date).isoformat() != trading_date:
        raise ValueError("report requires exact exchange trading_date")
    selected = sources(c, binding, trading_date=trading_date)
    no_trade_count = c.execute(
        text("""SELECT count(*) FROM agent_shadow.summary_outbox s
        JOIN agent_checkpoint.v3_autonomy_workflow_run r USING(run_id)
        WHERE r.trigger_payload->>'account_id' IN (:account,:typed) AND r.trigger_payload->>'decision_scope'=:scope
        AND r.trigger_payload->>'trading_date'=:day AND s.decision='NO_TRADE'"""),
        {
            "account": binding.account_id,
            "typed": "simulation_account_" + binding.account_id,
            "scope": binding.decision_scope,
            "day": trading_date,
        },
    ).scalar_one()
    counts = {kind: sum(i["kind"] == kind for i in selected) for kind in {i["kind"] for i in selected}}
    return {
        "schema": "arch006.daily-report.v1",
        "account_id": binding.account_id,
        "decision_scope": binding.decision_scope,
        "trading_date": trading_date,
        "evidence_scope": binding.evidence_scope,
        "source_detail_limit_per_kind": 1000,
        "no_trade_count": no_trade_count,
        "unknown_trading_date_sources_excluded": True,
        "details_may_be_truncated": any(v >= 1000 for v in counts.values()),
        "displayed_no_trade_count": sum(
            item["kind"] == "MAIN_SUMMARY" and item["facts"]["decision"] == "NO_TRADE" for item in selected
        ),
        "source_refs": [item["source_ref"] for item in selected],
        "sources": selected,
        "activation_allowed": False,
        "real_order_routing": False,
    }
