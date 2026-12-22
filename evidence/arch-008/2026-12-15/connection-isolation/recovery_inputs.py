"""Read-only audit of raw model bindings and learning after the Dec 15 interruption.

Positive control: every historical call must identify its own interrupted
workflow. Only counts leave the database client. This detects literal reference
reuse, not semantic similarity or what a remote model may infer.
"""

from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re

from sqlalchemy import create_engine, text

NIGHT = datetime.fromisoformat("2026-12-15T20:55:00+08:00")
CLOSED = datetime.fromisoformat("2026-12-15T23:00:00+08:00")
DAY = datetime.fromisoformat("2026-12-16T08:55:00+08:00")
END = datetime.fromisoformat("2026-12-16T15:10:00+08:00")
WINDOWS = {"control": (NIGHT, CLOSED), "day": (DAY, END)}
BASE = """
 WITH rr AS (
    SELECT run_id, created_at FROM agent_checkpoint.v3_autonomy_workflow_run
    WHERE created_at>=:lo AND created_at<:hi AND trigger_payload->>'account_id'=:account
      AND trigger_payload->>'decision_scope'=:scope AND trigger_payload->>'instrument'=ANY(:instruments)
 )
"""
ROLES = """
 SELECT r.run_id::text AS key, t.request_sha256 AS request_key, t.content_sha256 AS trace_key,
        t.content->>'status' AS status, (t.content->'input')::text AS payload,
        t.recorded_at, t.content->>'availability_issue' AS issue,
        t.content#>>'{provider_receipt,status}' AS provider
 FROM rr r JOIN agent_shadow.expert_trace t USING(run_id)
 WHERE t.recorded_at<:hi AND t.task_key<>'arch007:producer-claim'
 AND t.content->>'implementation_kind'='LLM_PROVIDER'
"""
SNAPSHOTS = """
 SELECT r.run_id::text AS key, (s.content->>'snapshot_at')::timestamptz AS cutoff,
     s.content->'learning_inputs' AS learning, s.content->'trade_review_inputs' AS reviews,
     a.content->>'evaluation_status' AS state, a.content->>'candidate_ready' AS ready
 FROM rr r
 LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT' AND s.recorded_at<:hi
 LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN' AND a.recorded_at<:hi
"""


def classify(values):
    if values is None:
        return "not_present"
    if not isinstance(values, list):
        return "not_an_array"
    return "nonempty" if values else "empty"


def summarize(old, snapshots, calls, start):
    assert len(old) == 111 and all(t.status != "COMPLETED" for t in old)
    interrupted = {t.key for t in old}
    assert len(interrupted) == 107
    assert all(json.loads(t.payload)["parent_run_id"] == t.key for t in old)
    identifiers = interrupted | {t.request_key for t in old} | {t.trace_key for t in old}
    assert all(isinstance(k, str) and len(k) >= 30 for k in identifiers)
    prior = re.compile("|".join(map(re.escape, sorted(identifiers))))
    snap = {r.key: r for r in snapshots}
    assert len(snap) == len(snapshots) and all(t.key in snap for t in calls)
    roles = Counter(
        {
            field: 0
            for field in (
                "complete",
                "parent_matches_current",
                "current_snapshot_time",
                "literal_prior_reference",
                "availability_flags",
                "missing_input",
                "snapshot_time_missing_or_different",
            )
        }
    )
    learning = Counter()
    old_links = set()
    with_issues = set()
    for t in calls:
        roles["complete"] += t.status == "COMPLETED" and t.provider == "completed"
        if t.issue:
            roles["availability_flags"] += 1
            with_issues.add(t.key)
        if not t.payload:
            roles["missing_input"] += 1
            continue
        if prior.search(t.payload):
            roles["literal_prior_reference"] += 1
            old_links.add(t.key)
        params = json.loads(t.payload)
        roles["parent_matches_current"] += params.get("parent_run_id") == t.key
        learning[classify(params.get("learning_inputs"))] += 1
        at = (params.get("snapshot") or {}).get("snapshot_at")
        stamp = snap[t.key].cutoff
        if at and stamp and datetime.fromisoformat(at) == stamp and start <= stamp <= t.recorded_at:
            roles["current_snapshot_time"] += 1
        else:
            roles["snapshot_time_missing_or_different"] += 1
    review_records = [z for r in snapshots if isinstance(r.reviews, list) for z in r.reviews]
    dated = [
        datetime.fromisoformat(z["recorded_at"]) for z in review_records if isinstance(z, dict) and z.get("recorded_at")
    ]
    return {
        "interrupted_workflows_checked": len(interrupted),
        "all_workflows": len(snapshots),
        "snapshots_present": sum(r.cutoff is not None for r in snapshots),
        "snapshot_learning": dict(Counter(classify(r.learning) for r in snapshots)),
        "snapshot_trade_reviews": dict(Counter(classify(r.reviews) for r in snapshots)),
        "trade_review_entries": len(review_records),
        "trade_review_entries_undated": len(review_records) - len(dated),
        "entries_recorded_since_outage_start": sum(t >= NIGHT for t in dated),
        "latest_review_at": max(dated).isoformat() if dated else None,
        "model_calls": len(calls),
        "workflows_with_model_calls": len({t.key for t in calls}),
        "workflows_with_literal_prior_reference": len(old_links),
        "role_learning_inputs": dict(learning),
        "role_checks": dict(roles),
        "workflows_with_availability_flag": len(with_issues),
        "not_evaluated": sum(r.state == "NOT_EVALUATED" for r in snapshots),
        "not_evaluated_yet_ready": sum(r.state == "NOT_EVALUATED" and r.ready == "true" for r in snapshots),
        "limits": "Search the persisted LLM input for any of the 107 interrupted run IDs, request hashes or trace hashes. Missing fields stay visible. Exact timestamps check binding only, not market quality or execution authority.",
    }


def report(period):
    start, end = WINDOWS[period]
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert cfg["decision_scope"] == "main-lh-i-simulation" and cfg["real_routing_enabled"] is False
    assert len(set(cfg["instruments"])) == 10
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=25000"},
    )
    try:
        with db.connect() as c, c.begin():
            c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            c.execute(text("SET LOCAL timezone='Asia/Shanghai'"))
            assert c.scalar(text("SHOW transaction_read_only")) == "on"
            stop = min(end, c.scalar(text("SELECT transaction_timestamp()")))
            assert start < stop

            def fetch(sql, lo, hi):
                return c.execute(
                    text(BASE + sql),
                    dict(
                        account=cfg["account_id"],
                        scope=cfg["decision_scope"],
                        instruments=cfg["instruments"],
                        lo=lo,
                        hi=hi,
                    ),
                ).all()

            old = fetch(ROLES, NIGHT, CLOSED)
            snaps = fetch(SNAPSHOTS, start, stop)
            calls = fetch(ROLES, start, stop)
    finally:
        db.dispose()
    out = summarize(old, snaps, calls, start)
    if period == "control":
        assert out["role_checks"]["literal_prior_reference"] == 111
        assert out["workflows_with_literal_prior_reference"] == 107
    return dict(
        window=period,
        from_inclusive=start.isoformat(),
        to_exclusive=stop.isoformat(),
        reached_cutoff=stop == end,
        **out,
    )


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("period", choices=WINDOWS)
    print(json.dumps(report(parser.parse_args().period), indent=2))
