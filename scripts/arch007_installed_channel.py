"""Delivery-only CLI bound to the reviewed installed production configuration."""

from __future__ import annotations
import argparse
import json
from pathlib import Path
from futures_agent_os.channel_gateway.grok_cli import main as channel_main

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {"status", "sync", "pull", "ack", "why", "report", "inbox", "process", "monitor", "register", "overview"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-runtime", type=Path, default=None)
    parser.add_argument("--database-url", default=None)
    parser.add_argument("action", choices=sorted(ALLOWED))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if args.action == "overview":
        if args.arguments:
            parser.error("overview accepts no extra arguments")
        from sqlalchemy import create_engine
        from futures_agent_os.channel_gateway.lh_i_operator_overview import overview, validate_config

        runtime = args.installed_runtime or ROOT / ".runtime/maint004/installed.json"
        config = json.loads(runtime.read_text())
        validate_config(config)
        engine = create_engine(
            args.database_url or "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp", pool_pre_ping=True
        )
        try:
            print(json.dumps(overview(engine, config), ensure_ascii=False, default=str))
        finally:
            engine.dispose()
        return 0
    args.installed_runtime = args.installed_runtime or ROOT / ".runtime/arch007-installed-runtime.json"
    config = json.loads(args.installed_runtime.read_text())
    if config.get("schema_version") != "arch007-installed-runtime/1" or config.get("real_routing_enabled") is not False:
        raise ValueError("EXACT_REVIEWED_PRODUCTION_BINDING_REQUIRED")
    prefix = [
        "--database-url",
        args.database_url or "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
        "--account",
        config["account_id"],
        "--scope",
        config["decision_scope"],
        "--strategy",
        config["strategy_ref"],
        "--conversation",
        "futures-agent-os",
        "--bot-id",
        "8315d4a6-5a65-4035-9b0b-80bde801988f",
        "--installed-config-version",
        config["config_version"],
    ]
    return channel_main(prefix + [args.action] + args.arguments)


if __name__ == "__main__":
    raise SystemExit(main())
