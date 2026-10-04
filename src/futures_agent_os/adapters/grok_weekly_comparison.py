"""GROK-007 weekly strategy comparison frozen every Saturday 10:00 Asia/Shanghai.

The report puts owned facts side by side: the week's simulation result, reviewed
trade episodes, research experiments and their tool metrics, candidate
validations, upgrade suggestions, and every registered research baseline. Bot
proposal versions and optional research references are reported separately;
older proposals remain unattributed. The Bot compares and
summarises; any upgrade still goes through ``lessons propose-upgrade`` and
explicit user approval.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text

from futures_agent_os.adapters.grok_operations import (
    MAX_REPORT_ROWS,
    SHANGHAI,
    _json,
    _ts,
    build_daily_report,
    digest,
)
from futures_agent_os.shared_kernel import EntityId

WEEKLY_KIND = "GROK_WEEKLY_STRATEGY_COMPARISON_V1"
WEEKLY_CUTOFF = time(10, 0)
SATURDAY = 5
MAX_BACKFILL_WEEKS = 8
QUALITY_KEYS = ("process_quality", "outcome_quality", "execution_quality", "market_path_quality")


def weekly_cutoff(week_ending: date) -> datetime:
    return datetime.combine(week_ending, WEEKLY_CUTOFF, SHANGHAI)


def _latest_saturday(now: datetime) -> date:
    local = now.astimezone(SHANGHAI)
    day = local.date() - timedelta(days=(local.weekday() - SATURDAY) % 7)
    return day if now >= weekly_cutoff(day) else day - timedelta(days=7)


def _closed_trade(connection: Connection, payload: dict[str, Any], work_status: str | None) -> dict[str, Any]:
    """A protective exit fill and, when already submitted, the Bot review of its closed episode."""
    fill_id = str(payload.get("fill_id"))
    fill = (
        connection.execute(
            text("""SELECT f.instrument,f.direction,f.quantity,f.price,f.filled_at,
                    coalesce(-sum(l.amount) FILTER (WHERE l.entry_type='FEE'),0) AS fee,
                    coalesce(sum(l.amount) FILTER (WHERE l.entry_type='REALIZED_PNL'),0) AS realized_pnl
                FROM fao.grok_simulation_fill f LEFT JOIN fao.grok_simulation_ledger l ON l.fill_id=f.fill_id
                WHERE f.fill_id=:id GROUP BY f.fill_id"""),
            {"id": EntityId.parse(fill_id).value},
        )
        .mappings()
        .first()
    )
    review = connection.execute(
        text("""SELECT r.trade_review FROM fao.grok_learning_trade_review r
            JOIN fao.grok_learning_episode e USING (episode_id) WHERE e.exit_fill_ids->>-1=:fill"""),
        {"fill": fill_id},
    ).scalar_one_or_none()
    closing = (
        connection.execute(
            text("""SELECT o.request_key,o.plan_id FROM fao.grok_simulation_fill f
                JOIN fao.grok_simulation_order o USING (order_id) WHERE f.fill_id=:id"""),
            {"id": EntityId.parse(fill_id).value},
        )
        .mappings()
        .one_or_none()
    )
    parts = [] if closing is None else closing["request_key"].split(":")
    if closing is not None and (len(parts) != 3 or parts[0] != "protection"):
        raise ValueError("closed trade lacks protective lot lineage")
    lot_id = None if closing is None else EntityId("position_lot", UUID(parts[1]))
    origins = (
        connection.execute(
            text("""SELECT d.request_key,d.proposal_direction,d.strategy_version,d.research_baseline_ref,
                    entry_fill.fill_id AS entry_fill_id
                FROM fao.grok_simulation_order opening
                JOIN fao.grok_simulation_fill entry_fill ON entry_fill.order_id=opening.order_id
                JOIN fao.grok_simulation_decision d ON d.order_id=opening.order_id
                WHERE opening.plan_id=:plan AND opening.source_ref<>'local-simulation:protection'"""),
            {"plan": None if closing is None else closing["plan_id"]},
        )
        .mappings()
        .all()
    )
    matched = [
        row
        for row in origins
        if EntityId.deterministic("position_lot", str(EntityId("fill", row["entry_fill_id"]))) == lot_id
    ]
    if len(matched) > 1:
        raise ValueError("closed trade has ambiguous proposal lineage")
    origin = matched[0] if matched else None
    return {
        "exit_fill_id": fill_id,
        "episode_ready": payload.get("episode_ready"),
        "instrument": None if fill is None else fill["instrument"],
        "exit_direction": None if fill is None else fill["direction"],
        "quantity": None if fill is None else str(fill["quantity"]),
        "exit_price": None if fill is None else str(fill["price"]),
        "fee": None if fill is None else str(fill["fee"]),
        "realized_pnl": None if fill is None else str(fill["realized_pnl"]),
        "closed_at": None if fill is None else _ts(fill["filled_at"]),
        "review_work_status": work_status,
        "reviewed": review is not None,
        "review": None if review is None else {key: review.get(key) for key in QUALITY_KEYS},
        "decision_request_id": None if origin is None else origin["request_key"],
        "proposal_direction": None if origin is None else origin["proposal_direction"],
        "strategy_version": None if origin is None else origin["strategy_version"],
        "research_baseline_ref": None if origin is None else origin["research_baseline_ref"],
    }


def _quality(trades: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    quality: dict[str, dict[str, int]] = {key: {} for key in QUALITY_KEYS}
    for trade in trades:
        if trade["review"] is not None:
            for key in QUALITY_KEYS:
                value = str(trade["review"][key])
                quality[key][value] = quality[key].get(value, 0) + 1
    return quality


def _all_review_quality(
    connection: Connection, window_start: datetime, window_end: datetime
) -> dict[str, dict[str, int]]:
    """Aggregate every linked review, including episodes beyond the display limit."""
    rows = (
        connection.execute(
            text("""SELECT r.trade_review->>'process_quality' AS process_quality,
                    r.trade_review->>'outcome_quality' AS outcome_quality,
                    r.trade_review->>'execution_quality' AS execution_quality,
                    r.trade_review->>'market_path_quality' AS market_path_quality
                FROM fao.grok_operator_work w
                JOIN fao.grok_learning_episode e ON e.exit_fill_ids->>-1=w.payload->>'fill_id'
                JOIN fao.grok_learning_trade_review r USING (episode_id)
                WHERE w.kind='TRADE_REVIEW' AND w.due_at>:start AND w.due_at<=:end"""),
            {"start": window_start, "end": window_end},
        )
        .mappings()
        .all()
    )
    return _quality([{"review": row} for row in rows])


def _section_size(rows: Sequence[Any]) -> dict[str, int | bool]:
    total = 0 if not rows else rows[0]["total_count"]
    return {"total": total, "displayed": len(rows), "truncated": total > len(rows)}


def build_weekly_report(
    connection: Connection,
    *,
    week_ending: date,
    window_start: datetime,
    window_end: datetime,
    generated_at: datetime,
) -> dict[str, Any]:
    window = {"start": window_start, "end": window_end}
    simulation = build_daily_report(
        connection, trading_date=None, window_start=window_start, window_end=window_end, generated_at=generated_at
    )
    closed = (
        connection.execute(
            text("""SELECT payload,status,count(*) OVER() AS total_count FROM fao.grok_operator_work
                WHERE kind='TRADE_REVIEW' AND due_at>:start AND due_at<=:end
                ORDER BY due_at,work_id LIMIT :limit"""),
            dict(window, limit=MAX_REPORT_ROWS),
        )
        .mappings()
        .all()
    )
    trades = [_closed_trade(connection, row["payload"], row["status"]) for row in closed]
    attribution = (
        connection.execute(
            text("""SELECT strategy_version,research_baseline_ref,proposal_direction,count(*) AS decisions
                FROM fao.grok_simulation_decision
                WHERE decision='TRADE' AND accepted_at>:start AND accepted_at<=:end
                GROUP BY strategy_version,research_baseline_ref,proposal_direction
                ORDER BY strategy_version NULLS FIRST,research_baseline_ref NULLS FIRST,proposal_direction NULLS FIRST"""),
            window,
        )
        .mappings()
        .all()
    )
    quality = _all_review_quality(connection, window_start, window_end)
    experiments = (
        connection.execute(
            text("""SELECT x.content_sha256,x.research_episode_id,x.candidate_id,x.instrument,x.verdict,x.payload,x.recorded_at,
                    b.strategy_ref AS registered_baseline_ref,
                    count(*) OVER() AS total_count
                FROM fao.grok_learning_experiment x
                LEFT JOIN fao.grok_learning_strategy_baseline b ON b.experiment_sha256=x.content_sha256
                    AND b.registered_at<=:end
                WHERE x.recorded_at>:start AND x.recorded_at<=:end
                ORDER BY x.recorded_at,x.content_sha256 LIMIT :limit"""),
            dict(window, limit=MAX_REPORT_ROWS),
        )
        .mappings()
        .all()
    )
    validations = (
        connection.execute(
            text("""SELECT validation_id,candidate_id,experiment_sha256,verdict,reason_codes,recorded_at,
                    count(*) OVER() AS total_count
                FROM fao.grok_learning_validation WHERE recorded_at>:start AND recorded_at<=:end
                ORDER BY recorded_at,validation_id LIMIT :limit"""),
            dict(window, limit=MAX_REPORT_ROWS),
        )
        .mappings()
        .all()
    )
    suggestions = (
        connection.execute(
            text("""SELECT suggestion_id,candidate_id,validation_id,recommendation,baseline_strategy_ref,
                    status,activation_allowed,created_at,count(*) OVER() AS total_count
                FROM fao.grok_learning_upgrade_suggestion
                WHERE created_at>:start AND created_at<=:end ORDER BY created_at,suggestion_id LIMIT :limit"""),
            dict(window, limit=MAX_REPORT_ROWS),
        )
        .mappings()
        .all()
    )
    baselines = (
        connection.execute(
            text("""SELECT b.strategy_ref,b.instrument,b.state,b.activation_allowed,b.registered_at,
                    b.experiment_sha256,x.verdict,count(*) OVER() AS total_count
                FROM fao.grok_learning_strategy_baseline b
                LEFT JOIN fao.grok_learning_experiment x ON x.content_sha256=b.experiment_sha256
                WHERE b.registered_at<=:end ORDER BY b.registered_at,b.strategy_ref LIMIT :limit"""),
            {"end": window_end, "limit": MAX_REPORT_ROWS},
        )
        .mappings()
        .all()
    )
    candidates = dict(
        connection.execute(
            text("""SELECT status,count(*) FROM fao.grok_learning_lesson_candidate
                WHERE created_at>:start AND created_at<=:end GROUP BY status"""),
            window,
        )
        .tuples()
        .all()
    )
    return {
        "report_kind": WEEKLY_KIND,
        "week_ending": week_ending.isoformat(),
        "timezone": "Asia/Shanghai",
        "window": {"start": _ts(window_start), "end": _ts(window_end)},
        "generated_at": _ts(generated_at),
        "simulation": {
            "account": simulation["account"],
            "week": simulation["day"],
            "decisions": simulation["decisions"],
            "open_positions": simulation["open_positions"],
            "research_work": simulation["research_work"],
            "proposal_strategy_attribution": [
                {
                    "strategy_version": row["strategy_version"],
                    "research_baseline_ref": row["research_baseline_ref"],
                    "proposal_direction": row["proposal_direction"],
                    "decision_count": row["decisions"],
                }
                for row in attribution
            ],
            "historical_unattributed_decisions": sum(
                row["decisions"] for row in attribution if row["strategy_version"] is None
            ),
            "research_baseline_attribution": "OPTIONAL_REFERENCE_ONLY_NO_ACTIVATION_AUTHORITY",
        },
        "episodes": trades,
        "review_quality_at_freeze": quality,
        "experiments": [
            {
                "experiment_sha256": row["content_sha256"],
                "research_episode_id": row["research_episode_id"],
                "candidate_id": None
                if row["candidate_id"] is None
                else str(EntityId("lesson_candidate", row["candidate_id"])),
                "instrument": row["instrument"],
                "verdict": row["verdict"],
                "registered_baseline_ref": row["registered_baseline_ref"],
                "mode": row["payload"].get("mode"),
                "primary_metric": (row["payload"].get("plan") or {}).get("primary_metric"),
                "control": (row["payload"].get("plan") or {}).get("control"),
                "tool_runs": [
                    {"tool": run.get("tool"), "status": run.get("status"), "metrics": run.get("metrics")}
                    for run in (row["payload"].get("result") or {}).get("tool_runs") or []
                ],
                "recorded_at": _ts(row["recorded_at"]),
            }
            for row in experiments
        ],
        "validations": [
            {
                "validation_id": str(EntityId("lesson_validation", row["validation_id"])),
                "candidate_id": str(EntityId("lesson_candidate", row["candidate_id"])),
                "experiment_sha256": row["experiment_sha256"],
                "verdict": row["verdict"],
                "reason_codes": row["reason_codes"],
                "recorded_at": _ts(row["recorded_at"]),
            }
            for row in validations
        ],
        "upgrade_suggestions": [
            {
                "suggestion_id": str(EntityId("strategy_upgrade_suggestion", row["suggestion_id"])),
                "candidate_id": str(EntityId("lesson_candidate", row["candidate_id"])),
                "validation_id": str(EntityId("lesson_validation", row["validation_id"])),
                "recommendation": row["recommendation"],
                "baseline_strategy_ref": row["baseline_strategy_ref"],
                "status": row["status"],
                "activation_allowed": row["activation_allowed"],
                "created_at": _ts(row["created_at"]),
            }
            for row in suggestions
        ],
        "baselines": [
            {
                "strategy_ref": row["strategy_ref"],
                "instrument": row["instrument"],
                "state": row["state"],
                "activation_allowed": row["activation_allowed"],
                "experiment_sha256": row["experiment_sha256"],
                "experiment_verdict": row["verdict"],
                "registered_at": _ts(row["registered_at"]),
            }
            for row in baselines
        ],
        "lesson_candidates_created": candidates,
        "row_limit": MAX_REPORT_ROWS,
        "sections": {
            "episodes": _section_size(closed),
            "experiments": _section_size(experiments),
            "validations": _section_size(validations),
            "upgrade_suggestions": _section_size(suggestions),
            "baselines": _section_size(baselines),
        },
        "activation_allowed": False,
        "execution_authority": False,
    }


def publish_weekly_reports(connection: Connection, now: datetime) -> int:
    """Freeze every passed Saturday cutoff since the last report; windows stay contiguous."""
    account_created = connection.execute(
        text("SELECT created_at FROM fao.grok_simulation_account WHERE singleton")
    ).scalar_one_or_none()
    if account_created is None:
        return 0
    last = (
        connection.execute(
            text("SELECT week_ending,window_end FROM fao.grok_operator_weekly_report ORDER BY week_ending DESC LIMIT 1")
        )
        .mappings()
        .first()
    )
    latest = _latest_saturday(now)
    window_start: datetime = account_created - timedelta(microseconds=1) if last is None else last["window_end"]
    if last is None:
        first = account_created.astimezone(SHANGHAI).date()
        first += timedelta(days=(SATURDAY - first.weekday()) % 7)
        if weekly_cutoff(first) < account_created:
            first += timedelta(days=7)
    else:
        first = last["week_ending"] + timedelta(days=7)
    batch_end = min(latest, first + timedelta(weeks=MAX_BACKFILL_WEEKS - 1))
    created = 0
    current = first
    while current <= batch_end:
        cutoff = weekly_cutoff(current)
        if cutoff > window_start:
            report = build_weekly_report(
                connection, week_ending=current, window_start=window_start, window_end=cutoff, generated_at=now
            )
            report_digest = digest(report)
            inserted = connection.execute(
                text("""INSERT INTO fao.grok_operator_weekly_report
                    (week_ending,window_start,window_end,report,report_sha256,generated_at)
                    VALUES (:week,:start,:end,CAST(:report AS jsonb),:sha,:now) ON CONFLICT (week_ending) DO NOTHING"""),
                {
                    "week": current,
                    "start": window_start,
                    "end": cutoff,
                    "report": _json(report),
                    "sha": report_digest,
                    "now": now,
                },
            ).rowcount
            if inserted:
                key = f"strategy-comparison:{current.isoformat()}"
                connection.execute(
                    text("""INSERT INTO fao.grok_operator_work
                        (work_id,dedupe_key,kind,status,payload,due_at,created_at,updated_at)
                        VALUES (:id,:key,'STRATEGY_COMPARISON','PENDING',CAST(:payload AS jsonb),:due,:now,:now)
                        ON CONFLICT (dedupe_key) DO NOTHING"""),
                    {
                        "id": EntityId.deterministic("agent_work_task", key).value,
                        "key": key,
                        "payload": _json(
                            {
                                "week_ending": current.isoformat(),
                                "window_start": _ts(window_start),
                                "window_end": _ts(cutoff),
                                "report_sha256": report_digest,
                            }
                        ),
                        "due": cutoff,
                        "now": now,
                    },
                )
                created += 1
            window_start = cutoff
        current += timedelta(days=7)
    return created


def stored_weekly_report(connection: Connection, week_ending: date | None) -> dict[str, Any] | None:
    row = (
        connection.execute(
            text("""SELECT week_ending,window_start,window_end,report,report_sha256,generated_at
                FROM fao.grok_operator_weekly_report
                WHERE CAST(:week AS date) IS NULL OR week_ending=CAST(:week AS date)
                ORDER BY week_ending DESC LIMIT 1"""),
            {"week": None if week_ending is None else week_ending.isoformat()},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    work = (
        connection.execute(
            text("SELECT work_id,status FROM fao.grok_operator_work WHERE dedupe_key=:key"),
            {"key": f"strategy-comparison:{row['week_ending'].isoformat()}"},
        )
        .mappings()
        .first()
    )
    live = []
    for trade in row["report"].get("episodes", []):
        status = connection.execute(
            text("SELECT status,payload FROM fao.grok_operator_work WHERE dedupe_key=:key"),
            {"key": f"review:{EntityId.parse(trade['exit_fill_id']).value}"},
        ).first()
        live.append(
            _closed_trade(connection, {"fill_id": trade["exit_fill_id"]}, None if status is None else status[0])
        )
    return {
        "week_ending": row["week_ending"].isoformat(),
        "frozen": True,
        "report_sha256": row["report_sha256"],
        "generated_at": _ts(row["generated_at"]),
        "report": row["report"],
        "live_review_quality": _all_review_quality(connection, row["window_start"], row["window_end"]),
        "live_reviews": [
            {
                "exit_fill_id": item["exit_fill_id"],
                "review_work_status": item["review_work_status"],
                "review": item["review"],
            }
            for item in live
        ],
        "comparison_work": None
        if work is None
        else {"work_id": str(EntityId("agent_work_task", work["work_id"])), "status": work["status"]},
        "execution_authority": False,
    }


__all__ = [
    "WEEKLY_KIND",
    "build_weekly_report",
    "publish_weekly_reports",
    "stored_weekly_report",
    "weekly_cutoff",
]
