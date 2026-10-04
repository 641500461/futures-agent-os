"""GROK-007 operating projections: daily reports, Bot routine cadence, service guards.

Daily reports are frozen by the single service owner from ledger, fill, lot and
mark facts; the Bot can only read them and acknowledge the exact digest. The
routine projection tells a scheduled Bot what to claim next and whether the
notify-worthy state changed since its previous check-in.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

from futures_agent_os.shared_kernel import EntityId, canonical_sha256

SHANGHAI = ZoneInfo("Asia/Shanghai")
REPORT_CUTOFF = time(15, 30)
REPORT_KIND = "GROK_DAILY_REPORT_V1"
MAX_BACKFILL_DAYS = 31
MAX_REPORT_ROWS = 100
ROUTINE_TARGET_SECONDS = 300
ROUTINE_HISTORY = 20
HEARTBEAT_STALE = timedelta(minutes=2)
QUOTE_FRESH = timedelta(seconds=120)


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _money(value: Decimal) -> str:
    return str(value)


def report_cutoff(trading_date: date) -> datetime:
    return datetime.combine(trading_date, REPORT_CUTOFF, SHANGHAI).astimezone(UTC)


def build_daily_report(
    connection: Connection,
    *,
    trading_date: date | None,
    window_start: datetime,
    window_end: datetime,
    generated_at: datetime,
) -> dict[str, Any]:
    """Deterministic report over ``(window_start, window_end]`` from owned facts only."""
    account = (
        connection.execute(
            text("SELECT account_id,initial_cash,cash,created_at FROM fao.grok_simulation_account WHERE singleton")
        )
        .mappings()
        .first()
    )
    if account is None:
        raise ValueError("simulation account has not been initialized")
    ledger = (
        connection.execute(
            text("""SELECT
                coalesce(sum(l.amount) FILTER (WHERE f.filled_at<=:end),0) AS total_at_end,
                coalesce(sum(l.amount) FILTER (WHERE f.filled_at<=:end AND l.entry_type='REALIZED_PNL'),0)
                    AS pnl_at_end,
                coalesce(-sum(l.amount) FILTER (WHERE f.filled_at<=:end AND l.entry_type='FEE'),0) AS fees_at_end,
                coalesce(sum(l.amount) FILTER (WHERE f.filled_at>:start AND f.filled_at<=:end
                    AND l.entry_type='REALIZED_PNL'),0) AS day_pnl,
                coalesce(-sum(l.amount) FILTER (WHERE f.filled_at>:start AND f.filled_at<=:end
                    AND l.entry_type='FEE'),0) AS day_fees,
                count(*) FILTER (WHERE f.filled_at>:end) AS entries_after_end,
                coalesce(sum(l.amount),0) AS total
                FROM fao.grok_simulation_ledger l JOIN fao.grok_simulation_fill f USING (fill_id)
                WHERE l.account_id=:account"""),
            {"start": window_start, "end": window_end, "account": account["account_id"]},
        )
        .mappings()
        .one()
    )
    if account["cash"] != account["initial_cash"] + ledger["total"]:
        raise ValueError("daily report ledger reconciliation failed")
    cash_at_end = account["initial_cash"] + ledger["total_at_end"]
    fills = (
        connection.execute(
            text("""SELECT f.fill_id,f.instrument,f.direction,f.quantity,f.price,f.fee,f.filled_at,
                o.source_ref,
                coalesce((SELECT amount FROM fao.grok_simulation_ledger l
                    WHERE l.fill_id=f.fill_id AND l.entry_type='REALIZED_PNL'),0) AS realized_pnl
                FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING (order_id)
                WHERE f.filled_at>:start AND f.filled_at<=:end
                ORDER BY f.filled_at,f.fill_id"""),
            {"start": window_start, "end": window_end},
        )
        .mappings()
        .all()
    )
    fills_after_end = connection.execute(
        text("SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_fill WHERE filled_at>:end)"), {"end": window_end}
    ).scalar_one()
    positions: dict[str, Any]
    if fills_after_end or ledger["entries_after_end"]:
        positions = {"available": False, "reason": "FILLS_AFTER_CUTOFF", "lots": [], "unrealized_pnl": None}
    else:
        lots = (
            connection.execute(
                text("""SELECT l.lot_id,l.instrument,l.direction,l.quantity,l.average_price,l.multiplier,
                    l.stop_price,l.opened_at,m.snapshot_id,m.bid_price,m.ask_price,m.as_of
                    FROM fao.grok_simulation_lot l
                    LEFT JOIN fao.grok_operator_mark m ON m.instrument=l.instrument AND m.as_of<=:end
                    WHERE l.account_id=:account ORDER BY l.opened_at,l.lot_id"""),
                {"end": window_end, "account": account["account_id"]},
            )
            .mappings()
            .all()
        )
        items = []
        total: Decimal | None = Decimal(0)
        for lot in lots:
            unrealized: Decimal | None = None
            mark = None
            if lot["as_of"] is not None:
                exit_price = lot["bid_price"] if lot["direction"] == "LONG" else lot["ask_price"]
                sign = 1 if lot["direction"] == "LONG" else -1
                unrealized = sign * (exit_price - lot["average_price"]) * lot["quantity"] * lot["multiplier"]
                mark = {
                    "snapshot_id": str(EntityId("market_snapshot", lot["snapshot_id"])),
                    "bid_price": str(lot["bid_price"]),
                    "ask_price": str(lot["ask_price"]),
                    "as_of": _ts(lot["as_of"]),
                    "age_seconds_at_cutoff": int((window_end - lot["as_of"]).total_seconds()),
                    "basis": "EXIT_SIDE_QUOTE",
                }
            if unrealized is None:
                total = None
            elif total is not None:
                total += unrealized
            items.append(
                {
                    "lot_id": str(EntityId("position_lot", lot["lot_id"])),
                    "instrument": lot["instrument"],
                    "direction": lot["direction"],
                    "quantity": str(lot["quantity"]),
                    "average_price": str(lot["average_price"]),
                    "multiplier": str(lot["multiplier"]),
                    "stop_price": str(lot["stop_price"]),
                    "opened_at": _ts(lot["opened_at"]),
                    "mark": mark,
                    "unrealized_pnl": None if unrealized is None else _money(unrealized),
                    "unrealized_reason": None if unrealized is not None else "MARK_UNAVAILABLE_AT_CUTOFF",
                }
            )
        positions = {
            "available": True,
            "reason": None,
            "lots": items,
            "unrealized_pnl": None if total is None else _money(total),
        }
    decisions = dict(
        connection.execute(
            text("""SELECT decision,count(*) FROM fao.grok_simulation_decision
                WHERE accepted_at>:start AND accepted_at<=:end GROUP BY decision"""),
            {"start": window_start, "end": window_end},
        )
        .tuples()
        .all()
    )
    review_fills = (
        connection.execute(
            text("""SELECT payload->>'fill_id' FROM fao.grok_operator_work
                WHERE kind='TRADE_REVIEW' AND due_at>:start AND due_at<=:end ORDER BY due_at,work_id"""),
            {"start": window_start, "end": window_end},
        )
        .scalars()
        .all()
    )
    research = dict(
        connection.execute(
            text("""SELECT status,count(*) FROM fao.grok_operator_work
                WHERE kind='RESEARCH_CONTEXT' AND due_at>:start AND due_at<=:end GROUP BY status"""),
            {"start": window_start, "end": window_end},
        )
        .tuples()
        .all()
    )
    outages = connection.execute(
        text("SELECT count(*) FROM fao.grok_simulation_outage WHERE started_at>:start AND started_at<=:end"),
        {"start": window_start, "end": window_end},
    ).scalar_one()
    market_events = connection.execute(
        text("""SELECT count(*) FROM fao.grok_simulation_market_event
            WHERE status='CONSUMED' AND available_time>:start AND available_time<=:end"""),
        {"start": window_start, "end": window_end},
    ).scalar_one()
    return {
        "report_kind": REPORT_KIND,
        "trading_date": None if trading_date is None else trading_date.isoformat(),
        "timezone": "Asia/Shanghai",
        "window": {"start": _ts(window_start), "end": _ts(window_end)},
        "generated_at": _ts(generated_at),
        "account": {
            "account_id": str(EntityId("simulation_account", account["account_id"])),
            "initial_cash": str(account["initial_cash"]),
            "cash_at_cutoff": _money(cash_at_end),
            "realized_pnl_cumulative": _money(ledger["pnl_at_end"]),
            "fees_cumulative": _money(ledger["fees_at_end"]),
            "reconciled_with_ledger": True,
        },
        "day": {
            "realized_pnl": _money(ledger["day_pnl"]),
            "fees": _money(ledger["day_fees"]),
            "net_realized": _money(ledger["day_pnl"] - ledger["day_fees"]),
            "fill_count": len(fills),
            "qualified_market_events": market_events,
            "outages_started": outages,
        },
        "fills": [
            {
                "fill_id": str(EntityId("fill", row["fill_id"])),
                "instrument": row["instrument"],
                "direction": row["direction"],
                "quantity": str(row["quantity"]),
                "price": str(row["price"]),
                "fee": str(row["fee"]),
                "realized_pnl": str(row["realized_pnl"]),
                "role": "PROTECTIVE_EXIT" if row["source_ref"] == "local-simulation:protection" else "ENTRY",
                "filled_at": _ts(row["filled_at"]),
            }
            for row in fills[:MAX_REPORT_ROWS]
        ],
        "fills_truncated": len(fills) > MAX_REPORT_ROWS,
        "open_positions": positions,
        "decisions": {key: decisions.get(key, 0) for key in ("TRADE", "NO_TRADE", "DEFER")},
        "closed_episode_fill_ids": list(review_fills[:MAX_REPORT_ROWS]),
        "research_work": {
            key: research.get(key, 0) for key in ("PENDING", "CLAIMED", "COMPLETED", "FAILED", "EXPIRED")
        },
        "execution_authority": False,
    }


def publish_daily_reports(connection: Connection, now: datetime) -> int:
    """Freeze missing reports for weekdays whose 15:30 cutoff passed and saw qualified quotes.

    A weekday without consumed quotes (exchange holiday or service outage)
    produces no report; its window folds into the next reported trading date,
    so a Friday night session is reported with the following Monday.
    """
    account_created = connection.execute(
        text("SELECT created_at FROM fao.grok_simulation_account WHERE singleton")
    ).scalar_one_or_none()
    if account_created is None:
        return 0
    last = (
        connection.execute(
            text("""SELECT trading_date,window_end FROM fao.grok_operator_daily_report
                ORDER BY trading_date DESC LIMIT 1""")
        )
        .mappings()
        .first()
    )
    # Windows are (start, end]; the first one must include facts stamped at account creation.
    window_start: datetime = account_created - timedelta(microseconds=1) if last is None else last["window_end"]
    first_date: date = (
        account_created.astimezone(SHANGHAI).date() if last is None else last["trading_date"] + timedelta(days=1)
    )
    today = now.astimezone(SHANGHAI).date()
    last_date = today if now >= report_cutoff(today) else today - timedelta(days=1)
    last_cutoff = report_cutoff(last_date)
    first_event = connection.execute(
        text("""SELECT min(available_time) FROM fao.grok_simulation_market_event
            WHERE status='CONSUMED' AND available_time>:start AND available_time<=:end"""),
        {"start": window_start, "end": last_cutoff},
    ).scalar_one()
    if first_event is None:
        return 0
    # No report is due before the first unreported qualified quote. Jumping
    # across empty days keeps a bounded batch from revisiting the same gap.
    candidate = first_event.astimezone(SHANGHAI).date()
    if first_event > report_cutoff(candidate):
        candidate += timedelta(days=1)
    while candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    first_date = max(first_date, candidate)
    last_date = min(last_date, first_date + timedelta(days=MAX_BACKFILL_DAYS - 1))
    created = 0
    current = first_date
    while current <= last_date:
        cutoff = report_cutoff(current)
        if current.weekday() < 5 and cutoff > window_start:
            traded = connection.execute(
                text("""SELECT EXISTS(SELECT 1 FROM fao.grok_simulation_market_event
                    WHERE status='CONSUMED' AND available_time>:start AND available_time<=:end)"""),
                {"start": window_start, "end": cutoff},
            ).scalar_one()
            if traded:
                report = build_daily_report(
                    connection, trading_date=current, window_start=window_start, window_end=cutoff, generated_at=now
                )
                report_digest = digest(report)
                inserted = connection.execute(
                    text("""INSERT INTO fao.grok_operator_daily_report
                        (trading_date,window_start,window_end,report,report_sha256,generated_at)
                        VALUES (:date,:start,:end,CAST(:report AS jsonb),:sha,:now)
                        ON CONFLICT (trading_date) DO NOTHING"""),
                    {
                        "date": current,
                        "start": window_start,
                        "end": cutoff,
                        "report": _json(report),
                        "sha": report_digest,
                        "now": now,
                    },
                ).rowcount
                if inserted:
                    key = f"daily-report:{current.isoformat()}"
                    connection.execute(
                        text("""INSERT INTO fao.grok_operator_work
                            (work_id,dedupe_key,kind,status,payload,due_at,created_at,updated_at)
                            VALUES (:id,:key,'DAILY_REPORT','PENDING',CAST(:payload AS jsonb),:due,:now,:now)
                            ON CONFLICT (dedupe_key) DO NOTHING"""),
                        {
                            "id": EntityId.deterministic("agent_work_task", key).value,
                            "key": key,
                            "payload": _json(
                                {
                                    "trading_date": current.isoformat(),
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
        current += timedelta(days=1)
    return created


def stored_report(connection: Connection, trading_date: date | None) -> dict[str, Any] | None:
    clause = "WHERE trading_date=:date" if trading_date is not None else "ORDER BY trading_date DESC LIMIT 1"
    row = (
        connection.execute(
            text(f"""SELECT trading_date,report,report_sha256,generated_at
                FROM fao.grok_operator_daily_report {clause}"""),
            {"date": trading_date},
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    report = dict(row["report"])
    fill_ids = report.get("closed_episode_fill_ids", [])
    live = []
    for fill_id in fill_ids:
        work = (
            connection.execute(
                text("""SELECT status FROM fao.grok_operator_work
                    WHERE kind='TRADE_REVIEW' AND payload->>'fill_id'=:fill"""),
                {"fill": fill_id},
            )
            .scalars()
            .first()
        )
        reviewed = connection.execute(
            text("""SELECT EXISTS(SELECT 1 FROM fao.grok_learning_trade_review r
                JOIN fao.grok_learning_episode e USING (episode_id) WHERE e.exit_fill_ids->>-1=:fill)"""),
            {"fill": fill_id},
        ).scalar_one()
        live.append({"fill_id": fill_id, "review_work_status": work, "reviewed": bool(reviewed)})
    work_row = (
        connection.execute(
            text("SELECT work_id,status FROM fao.grok_operator_work WHERE dedupe_key=:key"),
            {"key": f"daily-report:{row['trading_date'].isoformat()}"},
        )
        .mappings()
        .first()
    )
    return {
        "trading_date": row["trading_date"].isoformat(),
        "frozen": True,
        "report_sha256": row["report_sha256"],
        "generated_at": _ts(row["generated_at"]),
        "report": report,
        "live_reviews": live,
        "daily_report_work": None
        if work_row is None
        else {"work_id": str(EntityId("agent_work_task", work_row["work_id"])), "status": work_row["status"]},
    }


def preview_report(connection: Connection, now: datetime) -> dict[str, Any]:
    start = connection.execute(
        text("SELECT window_end FROM fao.grok_operator_daily_report ORDER BY trading_date DESC LIMIT 1")
    ).scalar_one_or_none()
    if start is None:
        created = connection.execute(
            text("SELECT created_at FROM fao.grok_simulation_account WHERE singleton")
        ).scalar_one_or_none()
        if created is None:
            raise ValueError("simulation account has not been initialized")
        start = created - timedelta(microseconds=1)
    if now <= start:
        now = start + timedelta(microseconds=1)
    report = build_daily_report(connection, trading_date=None, window_start=start, window_end=now, generated_at=now)
    return {"trading_date": None, "frozen": False, "report_sha256": None, "report": report}


# A review created with episode_ready=false (partial exit, missing source facts) can never be
# submitted, so it must not hold back reports; the Bot fails it with the missing reasons.
REPORT_KINDS_SQL = "'DAILY_REPORT','STRATEGY_COMPARISON'"
EARLIER_READY_REVIEW_SQL = """EXISTS (SELECT 1 FROM fao.grok_operator_work r
    WHERE r.kind='TRADE_REVIEW' AND r.status IN ('PENDING','CLAIMED') AND r.due_at<=w.due_at
    AND COALESCE((r.payload->>'episode_ready')::boolean, true))"""


def claimable_order_sql(kind_filter: bool) -> str:
    """Oldest actionable fact first; a daily report waits for earlier reviews; research last."""
    return f"""SELECT w.work_id,w.kind,w.payload,w.due_at,w.expires_at FROM fao.grok_operator_work w
        WHERE (w.status='PENDING' OR (w.status='CLAIMED' AND w.lease_until<=:now))
        AND w.due_at<=:now AND (w.expires_at IS NULL OR w.expires_at>:now)
        {"AND w.kind=:kind" if kind_filter else ""}
        AND NOT (w.kind IN ({REPORT_KINDS_SQL}) AND {EARLIER_READY_REVIEW_SQL})
        ORDER BY CASE w.kind WHEN 'RESEARCH_CONTEXT' THEN 1 ELSE 0 END, w.due_at,
            CASE w.kind WHEN 'TRADE_REVIEW' THEN 0 WHEN 'DAILY_REPORT' THEN 1 ELSE 2 END, w.work_id"""


def routine_projection(connection: Connection, now: datetime, *, context_eligible: bool) -> dict[str, Any]:
    service = (
        connection.execute(text("SELECT status,heartbeat_at,last_quote_at FROM fao.grok_simulation_service"))
        .mappings()
        .first()
    )
    paused = bool(
        connection.execute(text("SELECT paused FROM fao.grok_operator_control WHERE singleton")).scalar_one_or_none()
    )
    account = (
        connection.execute(text("SELECT account_id,cash FROM fao.grok_simulation_account WHERE singleton"))
        .mappings()
        .first()
    )
    lots = connection.execute(text("SELECT lot_id FROM fao.grok_simulation_lot ORDER BY lot_id")).scalars().all()
    latest_fill = connection.execute(
        text("SELECT fill_id FROM fao.grok_simulation_fill ORDER BY filled_at DESC,fill_id DESC LIMIT 1")
    ).scalar_one_or_none()
    stale_research = connection.execute(
        text("""SELECT count(*) FROM fao.grok_operator_work WHERE kind='RESEARCH_CONTEXT'
            AND status IN ('PENDING','CLAIMED') AND (
                expires_at<=:now OR (payload->>'expires_at')::timestamptz<=:now)"""),
        {"now": now},
    ).scalar_one()
    queue = connection.execute(text(claimable_order_sql(False) + " LIMIT 5"), {"now": now}).mappings().all()
    blocked_reports = connection.execute(
        text(f"""SELECT count(*) FROM fao.grok_operator_work w WHERE w.kind IN ({REPORT_KINDS_SQL})
            AND w.status='PENDING' AND {EARLIER_READY_REVIEW_SQL}""")
    ).scalar_one()
    counts = dict(
        connection.execute(
            text("""SELECT kind,count(*) FROM fao.grok_operator_work
                WHERE status IN ('PENDING','CLAIMED') AND (expires_at IS NULL OR expires_at>:now)
                AND (kind!='RESEARCH_CONTEXT' OR (payload->>'expires_at')::timestamptz>:now)
                GROUP BY kind"""),
            {"now": now},
        )
        .tuples()
        .all()
    )
    latest_report = connection.execute(
        text("SELECT trading_date FROM fao.grok_operator_daily_report ORDER BY trading_date DESC LIMIT 1")
    ).scalar_one_or_none()
    latest_week = connection.execute(
        text("SELECT week_ending FROM fao.grok_operator_weekly_report ORDER BY week_ending DESC LIMIT 1")
    ).scalar_one_or_none()
    service_attention = (
        service is None or service["status"] == "STOPPED" or now - service["heartbeat_at"] > HEARTBEAT_STALE
    )
    head = queue[0]["kind"] if queue else None
    if service_attention:
        action = "SERVICE_ATTENTION"
    elif head == "RESEARCH_CONTEXT" and (paused or not context_eligible):
        action = "IDLE"
    elif head is not None:
        action = f"CLAIM_{head}"
    else:
        action = "IDLE"
    notify_state = {
        "service_status": None if service is None else service["status"],
        "service_attention": service_attention,
        "paused": paused,
        "account_initialized": account is not None,
        "cash": None if account is None else str(account["cash"]),
        "lot_ids": [str(item) for item in lots],
        "latest_fill_id": None if latest_fill is None else str(latest_fill),
        "pending_trade_review": counts.get("TRADE_REVIEW", 0),
        "pending_daily_report": counts.get("DAILY_REPORT", 0),
        "pending_strategy_comparison": counts.get("STRATEGY_COMPARISON", 0),
        "latest_daily_report": None if latest_report is None else latest_report.isoformat(),
        "latest_weekly_report": None if latest_week is None else latest_week.isoformat(),
        "next_action": action if action != "CLAIM_RESEARCH_CONTEXT" else "IDLE",
    }
    state_digest = digest(notify_state)
    runs = (
        connection.execute(
            text("""SELECT submitted_at,state_digest FROM fao.grok_operator_routine_run
                ORDER BY submitted_at DESC,request_id DESC LIMIT :limit"""),
            {"limit": ROUTINE_HISTORY + 1},
        )
        .mappings()
        .all()
    )
    intervals = [(runs[i]["submitted_at"] - runs[i + 1]["submitted_at"]).total_seconds() for i in range(len(runs) - 1)]
    return {
        "next_action": action,
        "research_eligible": context_eligible and not paused,
        "paused": paused,
        "service_attention": service_attention,
        "queue": [
            {
                "work_id": str(EntityId("agent_work_task", row["work_id"])),
                "kind": row["kind"],
                "due_at": _ts(row["due_at"]),
            }
            for row in queue
        ],
        "pending": {
            key: counts.get(key, 0)
            for key in ("TRADE_REVIEW", "DAILY_REPORT", "STRATEGY_COMPARISON", "RESEARCH_CONTEXT")
        },
        "daily_reports_waiting_for_reviews": blocked_reports,
        "stale_research_to_skip": stale_research,
        "state": notify_state,
        "state_digest": state_digest,
        "last_checkin": None
        if not runs
        else {"submitted_at": _ts(runs[0]["submitted_at"]), "state_digest": runs[0]["state_digest"]},
        "notify_recommended": not runs or runs[0]["state_digest"] != state_digest,
        "cadence": {
            "target_interval_seconds": ROUTINE_TARGET_SECONDS,
            "observed_checkins": len(runs),
            "min_interval_seconds": min(intervals) if intervals else None,
            "median_interval_seconds": median(intervals) if intervals else None,
            "max_interval_seconds": max(intervals) if intervals else None,
            "field_verified": False,
        },
        "execution_authority": False,
    }


def service_guard(connection: Connection, action: str, now: datetime) -> dict[str, Any]:
    """Facts deciding whether a launchd action is safe; no process state is changed here."""
    service = (
        connection.execute(text("SELECT status,heartbeat_at,last_quote_at FROM fao.grok_simulation_service"))
        .mappings()
        .first()
    )
    control = connection.execute(
        text("SELECT paused,stop_token,stop_ack_token FROM fao.grok_operator_control WHERE singleton")
    ).first()
    paused = bool(control and control.paused)
    lots = connection.execute(text("SELECT count(*) FROM fao.grok_simulation_lot")).scalar_one()
    working = connection.execute(
        text("SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')")
    ).scalar_one()
    blocking: list[str] = []
    if action == "stop":
        if not paused:
            blocking.append("PAUSE_REQUIRED")
        if lots:
            blocking.append("OPEN_POSITIONS_NEED_PROTECTION")
        if working:
            blocking.append("WORKING_ORDERS")
    elif action == "restart":
        if control is not None and control.stop_token is not None:
            blocking.append("SERVICE_STOP_IN_PROGRESS")
        if service is None or service["status"] != "RUNNING":
            blocking.append("SERVICE_NOT_RUNNING_ON_LIVE_QUOTES")
        elif now - service["heartbeat_at"] > HEARTBEAT_STALE:
            blocking.append("HEARTBEAT_STALE")
        if service is None or service["last_quote_at"] is None or now - service["last_quote_at"] > QUOTE_FRESH:
            blocking.append("NO_FRESH_QUALIFIED_QUOTE")
    return {
        "action": action,
        "allowed": not blocking,
        "blocking": blocking,
        "facts": {
            "service_status": None if service is None else service["status"],
            "heartbeat_at": None if service is None else _ts(service["heartbeat_at"]),
            "last_quote_at": None
            if service is None or service["last_quote_at"] is None
            else _ts(service["last_quote_at"]),
            "paused": paused,
            "stop_requested": bool(control and control.stop_token is not None),
            "stop_acknowledged": bool(
                control and control.stop_token is not None and control.stop_ack_token == control.stop_token
            ),
            "open_lots": lots,
            "working_orders": working,
        },
    }


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _frozen(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_frozen(item) for item in value)
    if isinstance(value, dict):
        return {key: _frozen(item) for key, item in value.items()}
    return value


def digest(value: Any) -> str:
    return canonical_sha256(_frozen(value))


__all__ = [
    "REPORT_KIND",
    "build_daily_report",
    "claimable_order_sql",
    "preview_report",
    "publish_daily_reports",
    "report_cutoff",
    "routine_projection",
    "service_guard",
    "stored_report",
]
