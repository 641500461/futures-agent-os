"""Classify recorded opening and later Main slots using a read-only transaction."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
import json
from statistics import median

import psycopg
from psycopg.rows import dict_row


START = "2026-11-13T00:00:00+08:00"
END = "2026-12-01T15:00:00+08:00"
CONTRACTS = ["DCE.LH2701", "DCE.I2701"]
QUERY = """
WITH slots AS (
    SELECT r.run_id, r.created_at,
           r.trigger_payload->>'instrument' AS instrument,
           (r.trigger_payload->>'phase_start')::timestamptz AS phase_start,
           (r.trigger_payload->>'scheduled_for')::timestamptz AS due
    FROM agent_checkpoint.v3_autonomy_workflow_run r
    WHERE r.trigger_origin = 'SCHEDULE' AND r.trigger_payload->>'decision_scope' = 'main-lh-i-simulation'
      AND r.trigger_payload->>'instrument' = ANY(%(contracts)s)
      AND r.trigger_payload ? 'phase_start' AND r.trigger_payload ? 'scheduled_for'
      AND r.trigger_idempotency_key LIKE 'arch002:%%'
), ranked AS (
    SELECT slots.*, row_number() OVER (PARTITION BY instrument, due ORDER BY created_at, run_id) AS attempt
    FROM slots WHERE due >= %(start)s::timestamptz AND due < %(end)s::timestamptz
)
SELECT r.instrument, r.due, r.phase_start, r.attempt,
       extract(epoch FROM (r.created_at - r.due))::float AS enqueue_delay_seconds,
       s.content->>'snapshot_at' AS snapshot_at,
       jsonb_array_length(coalesce(s.content->'research_quote_window'->'records', '[]')) AS samples,
       a.content->'strategy_data_assessment'->>'status' AS data_status,
       a.content->'strategy_data_assessment'->'gaps' AS data_gaps,
       coalesce(a.content->>'candidate_ready' = 'true', false) AS candidate
FROM ranked r
LEFT JOIN agent_shadow.artifact s ON s.run_id = r.run_id AND s.kind = 'SNAPSHOT'
LEFT JOIN agent_shadow.artifact a ON a.run_id = r.run_id AND a.kind = 'OPPORTUNITY_SCAN'
ORDER BY r.due, r.instrument, r.attempt
"""


def summarize(rows):
    grouped = defaultdict(list)
    duplicate_attempts = 0
    for row in rows:
        if row["attempt"] != 1:
            duplicate_attempts += 1
            continue
        opening = row["due"] == row["phase_start"]
        group = row["due"].strftime("%H:%M") if opening else "later_in_phase"
        grouped[row["instrument"], group].append(row)
    details = []
    for (instrument, group), slots in sorted(grouped.items()):
        assessments = Counter(row["data_status"] or "NO_ASSESSMENT" for row in slots)
        thin_quotes = [row for row in slots if row["data_gaps"] == ["NEED_MORE_DATA:quotes"] and row["samples"] < 2]
        details.append(
            {
                "instrument": instrument,
                "local_slot": group,
                "slots": len(slots),
                "assessments": dict(assessments),
                "only_gap_was_quotes_with_under_two_samples": len(thin_quotes),
                "thin_quote_snapshots_before_second_minute": sum(
                    datetime.fromisoformat(row["snapshot_at"]) < row["due"] + timedelta(minutes=1)
                    for row in thin_quotes
                    if row["snapshot_at"] and group != "later_in_phase"
                ),
                "median_enqueue_delay_seconds": round(median(row["enqueue_delay_seconds"] for row in slots), 2),
                "candidates": sum(row["candidate"] for row in slots),
                "data_sufficient_snapshot_delay_seconds": [
                    round((datetime.fromisoformat(row["snapshot_at"]) - row["due"]).total_seconds(), 2)
                    for row in slots
                    if group != "later_in_phase" and row["data_status"] == "DATA_SUFFICIENT"
                ],
            }
        )
    totals = {}
    for phase_group in ("opening", "later"):
        items = [row for row in details if (row["local_slot"] == "later_in_phase") == (phase_group == "later")]
        assessments = Counter()
        for row in items:
            assessments.update(row["assessments"])
        totals[phase_group] = {
            "slots": sum(row["slots"] for row in items),
            "assessments": dict(assessments),
            "only_gap_was_quotes_with_under_two_samples": sum(
                row["only_gap_was_quotes_with_under_two_samples"] for row in items
            ),
            "thin_quote_snapshots_before_second_minute": sum(
                row["thin_quote_snapshots_before_second_minute"] for row in items
            ),
            "candidates": sum(row["candidates"] for row in items),
        }
    return {"duplicate_attempts_excluded": duplicate_attempts, "totals": totals, "details": details}


if __name__ == "__main__":
    with psycopg.connect(
        "dbname=fao_maint003_pilot user=qiu host=/tmp",
        options="-c default_transaction_read_only=on -c statement_timeout=10000 -c timezone=Asia/Shanghai",
        row_factory=dict_row,
    ) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        slots = conn.execute(QUERY, {"start": START, "end": END, "contracts": CONTRACTS}).fetchall()
    print(
        json.dumps(
            {
                "start_inclusive": START,
                "end_exclusive": END,
                "cohort": "earliest ordinary calendar record for each recorded exact-contract schedule slot",
                "read_only": True,
                **summarize(slots),
            },
            indent=2,
        )
    )
