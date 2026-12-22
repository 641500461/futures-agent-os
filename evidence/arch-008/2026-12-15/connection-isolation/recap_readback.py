"""Match the scheduled private summary to canonical run IDs without sending.

Call after the indicated local cutoff. Exports only aggregate facts, never
message text, route identifiers, account identifiers or delivery receipts.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from futures_agent_os.channel_gateway import feishu_main_activity as activity
from futures_agent_os.channel_gateway.grok_pull import digest
from futures_agent_os.channel_gateway.feishu_main_push import binding_key

TZ = ZoneInfo("Asia/Shanghai")
DAYS = {
    "previous": ("2026-12-14T16:00:39+08:00", "2026-12-15T15:10:00+08:00"),
    "next": ("2026-12-15T20:55:00+08:00", "2026-12-16T15:10:00+08:00"),
}


def report(period):
    rt = json.loads(Path(".runtime/feishu-main/routing.json").read_text())
    cfg = json.loads(Path(".runtime/maint004/installed.json").read_text())
    assert cfg["real_routing_enabled"] is False
    assert cfg["account_id"] == rt["account_id"] and len(set(cfg["instruments"])) == 10
    assert cfg["decision_scope"] == rt["decision_scope"] == "main-lh-i-simulation"
    a, b = [make_url(rt[key + "_database_url"]) for key in ("source", "queue")]
    assert a.database == "fao_maint003_pilot" and b.database != a.database
    for url in (a, b):
        assert url.get_backend_name() == "postgresql"
        assert url.query.get("host") == "/tmp" or url.host in {"localhost", "127.0.0.1"}

    def reader(url):
        return create_engine(
            url,
            hide_parameters=True,
            connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=12000"},
        )

    start, end = map(datetime.fromisoformat, DAYS[period])
    conversation = rt["chat_id"]
    key = "activity:" + binding_key(cfg, conversation)
    source, queue = reader(a), reader(b)
    try:
        with source.connect() as conn:
            assert conn.scalar(text("SHOW transaction_read_only")) == "on"
            assert conn.scalar(text("SELECT transaction_timestamp()")) >= end
        rows = [
            row
            for row in activity.activity_sources(source, cfg, details_since=start)
            if "calls" in row
            and start <= datetime.fromisoformat(row["created_at"]) < end
            and activity._activity_time(row) <= end
        ]
        ids = sorted(r["run_id"] for r in rows)
        assert ids and len(ids) == len(set(ids))
        ref = "main-activity:" + digest([key, ids])
        expected = activity.daily_activity_text(rows, tuple(cfg["instruments"]), ref)
        params = dict(
            key=key,
            conversation=conversation,
            scope=cfg["decision_scope"],
            account=cfg["account_id"].removeprefix("simulation_account_"),
            lo=end,
            hi=end.replace(hour=0, minute=0) + timedelta(days=1),
            identity="feishu-main:" + ref,
            expected=expected,
        )
        with queue.connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
            assert conn.scalar(text("SHOW transaction_read_only")) == "on"
            state = conn.execute(
                text("""SELECT state FROM fao.feishu_main_push_state WHERE binding_key=:key
                AND account_id::text=:account AND decision_scope=:scope AND conversation_id=:conversation"""),
                params,
            ).scalar_one()
            matches = (
                conn.execute(
                    text("""SELECT o.delivery_state,o.delivery_attempts,o.created_at,o.delivered_at,
                    o.payload->>'text'=:expected AS exact_text,o.payload->>'idempotency_key'=:identity AS exact_ref,
                    (SELECT COUNT(*) FROM fao.outbox_delivery_attempt att WHERE att.outbox_id=o.outbox_id
                    AND att.attempt_state='DELIVERED' AND NULLIF(att.provider_message_id,'') IS NOT NULL) AS receipts
                    FROM fao.outbox o WHERE o.conversation_id=:conversation AND o.channel='feishu'
                    AND o.created_at>=:lo AND o.created_at<:hi AND o.idempotency_key=:identity"""),
                    params,
                )
                .mappings()
                .all()
            )
            all_recaps = conn.scalar(
                text("""SELECT COUNT(*) FROM fao.outbox WHERE channel='feishu' AND conversation_id=:conversation
                AND idempotency_key LIKE 'feishu-main:main-activity:%' AND created_at>=:lo AND created_at<:hi"""),
                params,
            )
        same_day = state.get("last_recap_date") == end.date().isoformat()
        same_set = (
            (
                state["last_digest"]["run_ids"] == ids
                and state["last_digest"]["source_ref"] == ref
                and set(ids) <= set(state["seen"])
            )
            if same_day
            else None
        )
        delivered = len(matches) == 1 and matches[0]["delivery_state"] == "DELIVERED" and matches[0]["receipts"] == 1
        return {
            "window": period,
            "cutoff": end.isoformat(),
            "fresh_read_display_sha256": hashlib.sha256(Path(activity.__file__).read_bytes()).hexdigest(),
            "terminal_workflows": len(ids),
            "computed_states": dict(Counter(activity._daily_evaluation_states(rows).values())),
            "current_cursor_at_cutoff_date": same_day,
            "cursor_same_run_set_if_current": same_set,
            "summary_rows_after_cutoff_same_date": all_recaps,
            "exact_bound_outbox_rows": len(matches),
            "delivery": [
                {k: v.astimezone(TZ).isoformat() if isinstance(v, datetime) else v for k, v in m.items()}
                for m in matches
            ],
            "provider_acknowledged_single_summary": delivered and all_recaps == 1,
            "text_is_expected_to_match_current_module": period == "next",
            "read_only": True,
            "recipient_read_status": "NOT_OBSERVED",
        }
    finally:
        source.dispose()
        queue.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("period", choices=DAYS)
    args = parser.parse_args()
    try:
        result = report(args.period)
    except Exception as error:
        print(type(error).__name__, type(getattr(error, "orig", None)).__name__)
        raise SystemExit(1) from None
    print(json.dumps(result, indent=2, ensure_ascii=False))
