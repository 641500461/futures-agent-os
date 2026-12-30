"""Read-only, contract-level cross-check of the scheduled recap. No network client.

The state partition classifies terminal workflows once. A successful initial
assessment, its nomination and a later failure can coexist. Orders and fills
use the workflow's linked owner records as of readback, not synthetic tests.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.channel_gateway import feishu_main_activity as activity

PREVIOUS = ("2026-12-14T16:00:39+08:00", "2026-12-15T15:00:00+08:00")
NIGHT = "2026-12-15T20:55:00+08:00"
CROSS = "2026-12-15T23:00:00+08:00"
DAY = "2026-12-16T08:55:00+08:00"
END = "2026-12-16T15:10:00+08:00"
WINDOWS = {
    "previous": PREVIOUS,
    "night": (NIGHT, CROSS),
    "cross": (CROSS, DAY),
    "day": (DAY, END),
    "next": (NIGHT, END),
}
STATES = ("completed", "unavailable", "data", "closed", "unknown")


def summary(records):
    states = activity._daily_evaluation_states(records)
    assert len(states) == len(records) and set(states.values()) <= set(STATES)
    num = Counter(states.values())
    extra = Counter()
    metrics = (
        "model_assessments",
        "model_no_trade",
        "model_defer",
        "model_candidates",
        "rule_candidates",
        "nominating_workflows",
        "pre_trade_critic",
        "critic_pass",
        "ready",
        "model_availability_flags",
        "unfinished_chain_after_completed_assessment",
        "not_evaluated_marker",
    )
    for r in records:
        outputs = r["results"]
        calls = r["calls"]
        candidates = []
        critic = []
        for c in calls:
            role = c["task_key"]
            if role not in ("strategy", "pre_trade_critic") or c["implementation_kind"] != "LLM_PROVIDER":
                continue
            if (
                c["status"] == "COMPLETED"
                and c["provider_status"] == "completed"
                and c["provider_timed_out"] is False
                and (
                    not any(
                        c.get(k)
                        for k in (
                            "failure_code",
                            "validation_code",
                            "provider_failure_code",
                            "timeout_classification",
                            "deadline_exceeded",
                            "availability_issue",
                        )
                    )
                )
            ):
                if role == "strategy" and c["decision"] in ("CANDIDATE", "NO_TRADE", "DEFER"):
                    candidates.append(c["decision"])
                elif role == "pre_trade_critic" and c["critic_verdict"] in ("PASS", "REJECT", "DEFER", "REVISE"):
                    critic.append(c["critic_verdict"])
        assert len(candidates) <= 1 and len(critic) <= 1
        rule = any(isinstance(a.get("rule_candidate"), dict) and bool(a["rule_candidate"]) for a in outputs)
        extra["rule_candidates"] += rule
        extra["model_assessments"] += bool(candidates)
        extra["model_candidates"] += candidates == ["CANDIDATE"]
        extra["model_defer"] += candidates == ["DEFER"]
        extra["model_no_trade"] += candidates == ["NO_TRADE"]
        extra["nominating_workflows"] += rule or candidates == ["CANDIDATE"]
        extra["ready"] += any(a.get("candidate_ready") is True for a in outputs)
        extra["pre_trade_critic"] += bool(critic)
        extra["critic_pass"] += critic == ["PASS"]
        extra["model_availability_flags"] += any(
            c.get("availability_issue") in activity._AVAILABILITY_ISSUES for c in calls
        )
        incomplete = any(a.get("evaluation_status") == "NOT_EVALUATED" for a in outputs)
        extra["not_evaluated_marker"] += incomplete
        extra["unfinished_chain_after_completed_assessment"] += incomplete and states[str(r["run_id"])] == "completed"
    return {
        "flows": len(records),
        **{k: num[k] for k in STATES},
        **{k: extra[k] for k in metrics},
        "linked_orders": len({x for r in records for x in r["orders"]}),
        "linked_fills": len({x for r in records for x in r["fills"]}),
    }


def report(period):
    start, end = map(datetime.fromisoformat, WINDOWS[period])
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert cfg["real_routing_enabled"] is False and len(set(cfg["instruments"])) == 10
    assert cfg["decision_scope"] == "main-lh-i-simulation"
    db = create_engine(
        "postgresql+psycopg:///fao_maint003_pilot",
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=12000"},
    )
    try:
        with db.connect() as c:
            assert c.scalar(text("SHOW transaction_read_only")) == "on"
            observed = min(end, c.scalar(text("SELECT transaction_timestamp()")))
            assert observed > start
            # Limit detail extraction to the cohort. Historical run IDs are
            # never exported. This is a read-only filter, not a saved cursor.
            seen = tuple(
                c.execute(
                    text("""SELECT run_id::text FROM agent_checkpoint.v3_autonomy_workflow_run
              WHERE trigger_payload->>'decision_scope'=:scope AND (created_at<:start OR created_at>=:end)"""),
                    dict(scope=cfg["decision_scope"], start=start, end=observed),
                ).scalars()
            )
        rows = activity.activity_sources(db, cfg, seen_run_ids=seen, details_since=start)
    finally:
        db.dispose()
    eligible = [
        r
        for r in rows
        if "calls" in r
        and start <= datetime.fromisoformat(r["created_at"]) < observed
        and datetime.fromisoformat(r["updated_at"]) < observed
    ]
    all_counts = summary(eligible)
    by = {k: summary([r for r in eligible if r["instrument"] == k]) for k in cfg["instruments"]}
    for key, total in all_counts.items():
        assert sum(s[key] for s in by.values()) == total
    return dict(
        window=period,
        from_inclusive=start.isoformat(),
        to_exclusive=observed.isoformat(),
        reached_cutoff=observed == end,
        summary=all_counts,
        by_symbol=by,
        basis="Workflow start and terminal update both before the cutoff. Unique linked orders/fills at readback. Initial nominations and completed assessment remain visible after later blockage. Availability flags and NOT_EVALUATED markers exist only in newer versions.",
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("period", choices=WINDOWS)
    args = p.parse_args()
    print(json.dumps(report(args.period), indent=2, ensure_ascii=False))
