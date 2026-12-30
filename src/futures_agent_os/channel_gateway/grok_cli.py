"""Explicit isolated CLI for the project-specific futures-agent-os Grok Bot."""

from __future__ import annotations
import argparse
import json
import os
import sys
from datetime import datetime
from uuid import UUID
from sqlalchemy import create_engine
from .grok_pull import GrokPullBridge, GrokBinding
from .grok_sources import sync, resolve, report
from .grok_inbound import GrokInboundWorker


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="ARCH006 futures-agent-os Bot pull-only isolated gateway")
    parser.add_argument("--database-url", default=os.environ.get("FAO_DATABASE_URL"), required=False)
    parser.add_argument("--account", required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--strategy", action="append", required=True)
    parser.add_argument("--conversation", default="futures-agent-os")
    parser.add_argument("--bot-id", default="8315d4a6-5a65-4035-9b0b-80bde801988f")
    parser.add_argument("--actor", default="user:operator")
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("register", "sync", "status", "process", "owner-step", "monitor"):
        actions.add_parser(name)
    poll = actions.add_parser("pull")
    poll.add_argument("--worker", required=True)
    poll.add_argument("--limit", type=int, default=10)
    poll.add_argument("--lease-seconds", type=int, default=60)
    poll.add_argument("--resume", action="store_true", help="re-read active own leases without new attempts")
    ack = actions.add_parser("ack")
    for name in ("outbox-id", "worker", "content-sha256", "receipt-ref"):
        ack.add_argument("--" + name, required=True)
    ack.add_argument("--attempt-number", type=int, required=True)
    why = actions.add_parser("why")
    why.add_argument("--source-ref", required=True)
    why.add_argument("--full", action="store_true", help="include complete owner artifacts; default compact")
    daily = actions.add_parser("report")
    daily.add_argument("--trading-date", required=True)
    inbound = actions.add_parser("inbox")
    inbound.add_argument("--event-id", required=True)
    inbound.add_argument("--occurred-at", required=True)
    inbound.add_argument("--kind", choices=("WHY", "REPORT", "PAUSE", "RESUME", "STATUS", "QUESTION"), required=True)
    inbound.add_argument("--input", default="-", help="bounded request JSON file or stdin")
    parser.add_argument("--installed-config-version")
    args = parser.parse_args(argv)
    try:
        if not args.database_url:
            raise ValueError("explicit disposable database URL required")
        engine = create_engine(args.database_url, pool_pre_ping=True)
        binding = GrokBinding(
            args.account, args.scope, tuple(args.strategy), args.conversation, args.actor, args.bot_id
        )
        bridge = GrokPullBridge(engine, binding, installed_config_version=args.installed_config_version)
        binding = bridge.binding
        if args.action == "register":
            bridge.register()
            result = {"registered": True, "binding_key": binding.key, "bot_id": binding.bot_id}
        elif args.action == "sync":
            with engine.begin() as c:
                result = {"recorded": sync(c, bridge.store, binding), "delivery_level": "RECORDED"}
        elif args.action == "pull":
            result = {
                "items": bridge.pull(
                    worker_id=args.worker, limit=args.limit, lease_seconds=args.lease_seconds, resume=args.resume
                ),
                "delivery_level": "ATTEMPTED",
                "provider_ack": False,
                "user_read": False,
            }
        elif args.action == "ack":
            ok = bridge.acknowledge(
                outbox_id=UUID(args.outbox_id),
                attempt_number=args.attempt_number,
                worker_id=args.worker,
                content_sha256=args.content_sha256,
                receipt_ref=args.receipt_ref,
            )
            result = {
                "acknowledged": ok,
                "delivery_level": "SENT" if ok else "UNCHANGED",
                "provider_ack": False,
                "user_read": False,
            }
        elif args.action == "status":
            result = {"items": bridge.status()}
        elif args.action == "inbox":
            data = json.load(sys.stdin) if args.input == "-" else json.loads(open(args.input).read())
            if not isinstance(data, dict):
                raise ValueError("inbox payload must be one JSON object")
            result = bridge.ingest(
                event_id=args.event_id,
                kind=args.kind,
                payload=data,
                occurred_at=datetime.fromisoformat(args.occurred_at),
            )
        elif args.action == "process":
            result = {"processed": GrokInboundWorker(bridge).run_once()}
        elif args.action == "monitor":
            result = {
                "new_delivery_escalations": bridge.store.escalate_overdue_notifications(),
                "delivery_level": "UNCHANGED",
                "provider_ack": False,
                "user_read": False,
            }
        elif args.action == "owner-step":
            # Explicit isolated owner test step, never a production service control.
            from futures_agent_os.adapters.grok_operator import OperatorProcessor
            from sqlalchemy import text

            with engine.begin() as c:
                pending = (
                    c.execute(
                        text(
                            "SELECT request_id,command FROM fao.grok_operator_command WHERE status='PENDING' FOR UPDATE"
                        )
                    )
                    .mappings()
                    .all()
                )
                if any(
                    row["command"] not in {"pause", "resume"}
                    or not row["request_id"].startswith("arch006:" + binding.key[:20] + ":")
                    for row in pending
                ):
                    raise ValueError("owner-step refuses unrelated pending commands")
                result = {
                    "processed": OperatorProcessor().process_pending(c),
                    "scope": "ISOLATED_CANONICAL_OWNER_CONTROLS_ONLY",
                }
        elif args.action == "why":
            with engine.connect() as c:
                result = resolve(c, binding, args.source_ref)
                if not args.full and "kind" in result:
                    from .grok_pull import compact_source

                    result = compact_source(result)
        else:
            with engine.connect() as c:
                result = report(c, binding, trading_date=args.trading_date)
        print(
            json.dumps(
                {
                    "protocol_version": "arch006.grok-pull.v1",
                    "bot_name": "futures-agent-os",
                    "bot_id": binding.bot_id,
                    "binding_key": binding.key,
                    "result": result,
                },
                ensure_ascii=False,
                default=str,
            )
        )
        engine.dispose()
        return 0
    except (ValueError, TypeError, KeyError) as error:
        print(
            json.dumps(
                {"protocol_version": "arch006.grok-pull.v1", "status": "FAILED", "error": str(error)},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
