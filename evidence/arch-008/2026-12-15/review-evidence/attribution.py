"""Read-only count attribution; no account identity, amounts or market rows leave SQL.

Caller supplies an already read-only SQLAlchemy transaction. This module neither
opens a connection nor changes transaction state. Cohort uses run creation time;
related events use their own persisted event times, always [start,end).
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

SQL = """WITH cohort AS (
 SELECT r.run_id,r.trigger_payload->>'account_id' AS account_ref
 FROM agent_checkpoint.v3_autonomy_workflow_run r
 WHERE r.created_at>=:start AND r.created_at<:end
 AND r.trigger_payload->>'decision_scope'=:scope
), intents AS (
 SELECT i.* FROM fao.arch_trade_intent i
 WHERE i.recorded_at<:end AND EXISTS (
 SELECT 1 FROM cohort r WHERE i.request_key='arch007:'||r.run_id::text)
), direct AS (
 SELECT DISTINCT o.order_id,o.plan_id,o.account_id,o.accepted_at
 FROM fao.grok_simulation_order o JOIN intents i ON i.order_id=o.order_id
 WHERE i.outcome='RESOLVED' AND o.accepted_at<:end AND o.source_ref='local-simulation:grok-002'
 AND EXISTS (SELECT 1 FROM cohort r
 WHERE i.request_key='arch007:'||r.run_id::text
 AND r.account_ref='simulation_account_'||o.account_id::text)
), protection_candidates AS (
 SELECT o.order_id,COUNT(DISTINCT d.order_id) AS parents
 FROM fao.grok_simulation_order o JOIN direct d
 ON o.plan_id=d.plan_id AND o.account_id=d.account_id
 WHERE o.source_ref='local-simulation:protection'
 AND o.request_key LIKE 'protection:%'
 GROUP BY o.order_id
), linked AS (
 SELECT order_id,'direct' AS kind FROM direct
 UNION ALL
 SELECT order_id,'protection' AS kind FROM protection_candidates WHERE parents=1
), linked_fills AS (
 SELECT f.fill_id,f.filled_at,x.kind FROM fao.grok_simulation_fill f
 JOIN linked x USING(order_id) WHERE f.filled_at<:end
), episodes AS (
 SELECT e.episode_key FROM fao.arch_learning_episode e
 WHERE e.reviewed_at<:end AND EXISTS (
 SELECT 1 FROM direct d WHERE e.source#>>'{entry,order_id}'=d.order_id::text
 AND e.account_id=d.account_id)
), scope_accounts AS (
 SELECT DISTINCT r.trigger_payload->>'account_id' AS account_ref
 FROM agent_checkpoint.v3_autonomy_workflow_run r
 WHERE r.created_at<:end AND r.trigger_payload->>'decision_scope'=:scope
), context_orders AS (
 SELECT o.order_id,o.source_ref FROM fao.grok_simulation_order o
 WHERE EXISTS (SELECT 1 FROM scope_accounts a
 WHERE a.account_ref='simulation_account_'||o.account_id::text)
 AND ((o.source_ref<>'local-simulation:protection'
 AND o.accepted_at>=:start AND o.accepted_at<:end)
 OR (o.source_ref='local-simulation:protection' AND EXISTS (
 SELECT 1 FROM fao.grok_simulation_fill f WHERE f.order_id=o.order_id
 AND f.filled_at>=:start AND f.filled_at<:end)))
)
SELECT
 (SELECT COUNT(*) FROM cohort) AS workflow_runs,
 (SELECT COUNT(*) FROM agent_shadow.expert_trace t JOIN cohort r USING(run_id)
 WHERE t.recorded_at>=:start AND t.recorded_at<:end
 AND t.task_key<>'arch007:producer-claim') AS expert_traces,
 (SELECT COUNT(*) FROM agent_shadow.full_plan_review v
 WHERE v.recorded_at>=:start AND v.recorded_at<:end AND EXISTS (
 SELECT 1 FROM cohort r WHERE v.content->>'producer_run_ref'='arch007:'||r.run_id::text||':'||v.role)) AS full_plan_reviews,
 (SELECT COUNT(*) FROM intents) AS cohort_intent_links_as_of_end,
 (SELECT COUNT(*) FROM intents WHERE recorded_at<:start) AS cohort_intent_links_recorded_before_start,
 (SELECT COUNT(*) FROM intents WHERE recorded_at>=:start) AS intent_records,
 (SELECT COUNT(*) FROM intents WHERE recorded_at>=:start AND outcome='RESOLVED') AS resolved_intents,
 (SELECT COUNT(*) FROM intents WHERE recorded_at>=:start AND outcome='DEFER') AS deferred_intents,
 (SELECT COUNT(*) FROM intents WHERE recorded_at>=:start AND outcome='REJECT') AS rejected_intents,
 (SELECT COUNT(*) FROM direct) AS linked_direct_orders_as_of_end,
 (SELECT COUNT(*) FROM direct WHERE accepted_at>=:start) AS direct_orders,
 (SELECT COUNT(*) FROM protection_candidates p WHERE p.parents=1 AND EXISTS (
 SELECT 1 FROM fao.grok_simulation_fill f WHERE f.order_id=p.order_id
 AND f.filled_at>=:start AND f.filled_at<:end)) AS protection_orders,
 (SELECT COUNT(*) FROM protection_candidates p WHERE p.parents>1 AND EXISTS (
 SELECT 1 FROM fao.grok_simulation_fill f WHERE f.order_id=p.order_id
 AND f.filled_at>=:start AND f.filled_at<:end)) AS ambiguous_protection_orders,
 (SELECT COUNT(*) FROM linked_fills WHERE filled_at>=:start AND kind='direct') AS direct_fills,
 (SELECT COUNT(*) FROM linked_fills WHERE filled_at>=:start AND kind='protection') AS protection_fills,
 (SELECT COUNT(*) FROM fao.grok_simulation_ledger l JOIN linked_fills f USING(fill_id)
 WHERE l.recorded_at>=:start AND l.recorded_at<:end) AS ledger_entries,
 (SELECT COUNT(*) FROM fao.arch_learning_episode e JOIN episodes x USING(episode_key)
 WHERE e.reviewed_at>=:start AND e.reviewed_at<:end) AS learning_reviews,
 (SELECT COUNT(*) FROM fao.arch_learning_freeze f JOIN episodes x USING(episode_key)
 WHERE f.frozen_at>=:start AND f.frozen_at<:end) AS learning_freezes,
 (SELECT COUNT(*) FROM fao.arch_learning_result l JOIN episodes x USING(episode_key)
 WHERE l.recorded_at>=:start AND l.recorded_at<:end) AS learning_results,
 (SELECT COUNT(*) FROM context_orders o WHERE NOT EXISTS (
 SELECT 1 FROM linked x WHERE x.order_id=o.order_id)) AS account_context_orders_not_cohort
"""

COUNTS = (
    "cohort_intent_links_as_of_end",
    "cohort_intent_links_recorded_before_start",
    "workflow_runs",
    "expert_traces",
    "full_plan_reviews",
    "intent_records",
    "resolved_intents",
    "deferred_intents",
    "rejected_intents",
    "linked_direct_orders_as_of_end",
    "direct_orders",
    "protection_orders",
    "ambiguous_protection_orders",
    "direct_fills",
    "protection_fills",
    "ledger_entries",
    "learning_reviews",
    "learning_freezes",
    "learning_results",
    "account_context_orders_not_cohort",
)


def attribution(c: Connection, params: Mapping[str, Any]) -> dict[str, Any]:
    """Return fixed-schema aggregate counts; never fetch raw economic payloads."""
    start, end, scope = (params.get(key) for key in ("start", "end", "scope"))
    if (
        not isinstance(start, datetime)
        or not isinstance(end, datetime)
        or start.tzinfo is None
        or start.utcoffset() is None
        or end.tzinfo is None
        or end.utcoffset() is None
        or end <= start
        or scope != "main-lh-i-simulation"
    ):
        raise ValueError("EXPECTED_AWARE_ORDERED_WINDOW_AND_SIMULATION_SCOPE")
    row = c.execute(text(SQL), {"start": start, "end": end, "scope": scope}).mappings().one()
    counts = {key: int(row[key]) if key in row and row[key] is not None else None for key in COUNTS}
    return {
        "schema_version": "arch008-workflow-attribution/1",
        "window": {"start": start.isoformat(), "end": end.isoformat(), "scope": scope, "interval": "[start,end)"},
        "counts": counts,
        "basis": [
            "Cohort=workflow created in window and exact scope; event counts independently window-filtered.",
            "Intent request key arch007:<run UUID>; direct order FK plus exact account identity; deduplicate order IDs.",
            "Full reviews use exact arch007:<run UUID>:<role> producer reference; traces use run FK.",
            "Protection uses same account/plan as exactly one linked direct order, protection source/key; event time is fill time, not accepted_at (which copies lot opening time).",
            "Ledger uses linked fill FK and recorded_at; learning uses canonical source.entry.order_id and account, then episode FK.",
        ],
        "limitations": [
            "Account context not cohort is NOT attributed to scope/workflow: it can include older runs, other scopes, manual orders or ambiguous lineage. Not a global database count.",
            "Orders reused across intent aliases counted once; linked_direct_orders_as_of_end may predate window. Copied intent recorded_at may also predate requesting run.",
            "Plan/account match proves persisted lineage, not a per-lot opening-fill link; multiple candidate parents excluded as ambiguous.",
            "Only workflows created in window are cohort; effects from earlier workflows remain outside cohort even if they occur now.",
            "Learning counts stored artifacts only, not model calls, learned-policy activation or completed experimental validity.",
            "Caller must run under strictly read-only repeatable snapshot; this function cannot certify transaction isolation or current mutable-row historical state.",
        ],
    }
