"""Independent isolated delivery projection/inbox worker, with no LLM or trading loop."""

from __future__ import annotations
import argparse
import json
import time
from sqlalchemy import create_engine
from futures_agent_os.channel_gateway.grok_pull import GrokBinding, GrokPullBridge
from futures_agent_os.channel_gateway.grok_inbound import GrokInboundWorker
from futures_agent_os.channel_gateway.grok_sources import sync


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--account", required=True)
    parser.add_argument("--scope", required=True)
    parser.add_argument("--strategy", required=True, action="append")
    parser.add_argument("--conversation", default="futures-agent-os")
    parser.add_argument("--bot-id", default="8315d4a6-5a65-4035-9b0b-80bde801988f")
    parser.add_argument("--installed-config-version")
    parser.add_argument("--steps", type=int, default=1)
    parser.add_argument("--forever", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=5)
    args = parser.parse_args()
    if args.steps < 1 or not 1 <= args.poll_seconds <= 60:
        parser.error("steps must be positive; poll seconds 1..60")
    engine = create_engine(args.database_url, pool_pre_ping=True)
    binding = GrokBinding(args.account, args.scope, tuple(args.strategy), args.conversation, bot_id=args.bot_id)
    bridge = GrokPullBridge(engine, binding, installed_config_version=args.installed_config_version)
    binding = bridge.binding
    bridge.register()
    step = 0
    while args.forever or step < args.steps:
        step += 1
        try:
            with engine.begin() as c:
                recorded = sync(c, bridge.store, binding)
            processed = GrokInboundWorker(bridge).run_once()
            escalated = bridge.store.escalate_overdue_notifications()
            result = {
                "recorded": recorded,
                "processed": processed,
                "escalations": escalated,
                "delivery_level": "RECORDED_ONLY_UNTIL_BOT_PULL_AND_EXACT_ACK",
            }
        except Exception as error:
            # This process is not a callback from an owner fill/review transaction.
            result = {"status": "RETRY", "error_kind": type(error).__name__}
        print(json.dumps({"schema": "arch006.channel-worker.v1", "step": step, "result": result}), flush=True)
        if args.forever or step < args.steps:
            time.sleep(args.poll_seconds)
    engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
