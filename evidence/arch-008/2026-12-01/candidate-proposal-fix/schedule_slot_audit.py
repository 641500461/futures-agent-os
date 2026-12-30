"""Reconcile archived Main runs with their actual scheduled slots, read-only."""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text


LOCAL = ZoneInfo("Asia/Shanghai")
SQL = text("""
SELECT w.run_id::text,w.created_at,w.run_status,
       w.trigger_payload->>'instrument' AS instrument,
       w.trigger_payload->>'scheduled_for' AS scheduled_for,
       w.trigger_payload->>'trading_date' AS trading_date,
       w.trigger_payload->>'calendar_sha256' AS calendar_hash,
       w.trigger_payload->>'calendar_source_ref' AS calendar_source,
       pin.content->'producer_claim'->>'generation' AS generation,
       snapshot.content->>'expired' AS expired,
       snapshot.content->>'source' AS market_source,
       model.content->>'status' AS select_status,
       model.content->'output'->>'decision' AS select_decision,
       model.content->>'failure_code' AS select_failure,
       result.content->>'decision' AS graph_decision,
       result.content->>'failure_code' AS graph_failure,
       result.content->'strategy_data_assessment'->>'status' AS strategy_data_status,
       result.content->>'candidate_ready'='true' AS ready,
       o.request_key IS NOT NULL AS owner_intent,o.order_id IS NOT NULL AS owner_order
  FROM agent_checkpoint.v3_autonomy_workflow_run w
  JOIN agent_shadow.expert_trace pin ON pin.run_id=w.run_id AND pin.task_key='arch007:producer-claim'
  LEFT JOIN agent_shadow.expert_trace model ON model.run_id=w.run_id AND model.task_key='main_select'
  LEFT JOIN agent_shadow.artifact snapshot ON snapshot.run_id=w.run_id AND snapshot.kind='SNAPSHOT'
  LEFT JOIN agent_shadow.artifact result ON result.run_id=w.run_id AND result.kind='OPPORTUNITY_SCAN'
  LEFT JOIN fao.arch_trade_intent o ON o.request_key='arch007:'||w.run_id::text
 WHERE w.run_id=ANY(CAST(:ids AS uuid[]))
   AND w.trigger_origin='SCHEDULE'
   AND w.run_status IN ('COMPLETED','FAILED','DEFERRED')
   AND w.trigger_payload->>'decision_scope'=:scope
   AND pin.content->'producer_claim'->>'producer_id'='internal-main'
   AND pin.content->'producer_claim'->>'account_id'=:account
   AND pin.content->'producer_claim'->>'decision_scope'=:scope
 ORDER BY w.created_at,w.run_id
""")


def read_cohort(archive, manifest):
    fixed = json.loads(archive.read_text())
    ids = {row["run_id"] for row in fixed["runs"]}
    assert len(ids) == len(fixed["runs"]) == 663
    config = json.loads(manifest.read_text())
    assert config["db_url"] == "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp"
    engine = create_engine(
        config["db_url"],
        hide_parameters=True,
        connect_args={
            "options": "-c default_transaction_read_only=on -c statement_timeout=15000",
        },
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection, connection.begin():
            connection.execute(text("SET TRANSACTION READ ONLY"))
            rows = [
                dict(row)
                for row in connection.execute(
                    SQL,
                    {
                        "ids": sorted(ids),
                        "scope": config["scope"],
                        "account": config["account_id"],
                    },
                ).mappings()
            ]
    finally:
        engine.dispose()
    assert ids == {row["run_id"] for row in rows} and len(rows) == len(ids)
    assert {row["instrument"] for row in rows} == {"DCE.LH2701"}
    return rows


def by_day(rows):
    groups = defaultdict(list)
    for row in rows:
        due = datetime.fromisoformat(row["scheduled_for"]).astimezone(LOCAL)
        assert due.date().isoformat() == row["trading_date"] == row["created_at"].astimezone(LOCAL).date().isoformat()
        groups[row["trading_date"]].append((due, row))
    return dict(groups)


def quote_qualified(row):
    return row["expired"] == "false" and row["market_source"] == "qualified_ram_q4_bid_ask_quotes"


def graph_state(row):
    if row["ready"]:
        return "candidate_ready"
    if row["expired"] == "true":
        return "expired_before_model"
    if row["graph_failure"]:
        return f"failure:{row['graph_failure']}"
    if row["strategy_data_status"] == "BLOCKED":
        return "strategy_data_blocked"
    if row["strategy_data_status"] == "DATA_SUFFICIENT" and row["graph_decision"] in {"DEFER", "NO_TRADE"}:
        return f"data_sufficient:{row['graph_decision']}"
    return "other_without_ready_candidate"


def counts(group):
    slots = defaultdict(list)
    for due, row in group:
        slots[due].append(row)
    return dict(
        terminal_rows=len(group),
        distinct_due_slots=len(slots),
        additional_rows_same_due_slot=len(group) - len(slots),
        slots_with_repeats=sum(len(members) > 1 for members in slots.values()),
        distinct_calendar_hashes=len({row["calendar_hash"] for _, row in group}),
        expired_rows=sum(row["expired"] == "true" for _, row in group),
        qualified_quote_rows=sum(quote_qualified(row) for _, row in group),
        slots_with_qualified_quote=sum(any(quote_qualified(row) for row in members) for members in slots.values()),
        slots_with_select_receipt=sum(
            any(row["select_status"] is not None for row in members) for members in slots.values()
        ),
        slots_with_completed_select=sum(
            any(row["select_status"] == "COMPLETED" for row in members) for members in slots.values()
        ),
        select_receipt_states=Counter(row["select_status"] or "NO_RECEIPT" for _, row in group),
        completed_select_decisions=Counter(
            row["select_decision"] for _, row in group if row["select_status"] == "COMPLETED"
        ),
        select_failures=Counter(row["select_failure"] for _, row in group if row["select_failure"]),
        graph_row_states=Counter(graph_state(row) for _, row in group),
        candidate_ready_rows=sum(row["ready"] is True for _, row in group),
        owner_intent_rows=sum(row["owner_intent"] for _, row in group),
        owner_order_rows=sum(row["owner_order"] for _, row in group),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    groups = by_day(read_cohort(args.archive, args.manifest))
    all_rows = [item for group in groups.values() for item in group]
    subsequent = [item for day, group in groups.items() if day > "2026-11-12" for item in group]
    duplicate_nov24 = [
        dict(row, due_local=due.isoformat()) for due, row in groups["2026-11-24"] if due.strftime("%H:%M") == "10:00"
    ]
    result = {
        "status": "READ_ONLY_ORIGINAL_663_SLOT_RECONCILIATION",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "archive_sha256": sha256(args.archive.read_bytes()).hexdigest(),
        "production_writes": 0,
        "model_calls": 0,
        "full_sample": counts(all_rows),
        "after_2026_11_12": counts(subsequent),
        "days": {day: counts(group) for day, group in groups.items()},
        "nov24_1000_source_revision_example": duplicate_nov24,
        "slot_identity": "Exact instrument/scope and timezone-aware scheduled_for from authoritative workflow row",
        "limits": [
            "Repeated work rows are counted once per scheduled slot, even when calendar versions changed.",
            "Quote qualification denotes stored source/expiry status, not all strategy data gates.",
            "A select receipt records attempted work, while a completed select does not prove candidate quality.",
        ],
    }
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n")


if __name__ == "__main__":
    main()
