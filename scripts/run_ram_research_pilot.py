#!/usr/bin/env python3
"""Run the isolated RAM-only live research pilot; Ctrl-C stops cleanly."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path

from futures_agent_os.adapters.ram_research_pilot import RamResearchPilot
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.adapters.tqsdk_ram_stream import stream_tq_research_quotes
from futures_agent_os.adapters.tqsdk_readiness import load_tq_source_use_grants
from futures_agent_os.reference_market_data.event_quote_retention import EventQuoteJournal


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials-file", required=True, type=Path)
    parser.add_argument("--grant-file", required=True, type=Path)
    parser.add_argument("--journal", required=True, type=Path)
    parser.add_argument("--symbols", nargs="+", required=True)
    parser.add_argument("--duration-seconds", type=float)
    parser.add_argument("--decision-interval-seconds", type=int, default=60)
    args = parser.parse_args()
    account, password = load_tq_credentials(args.credentials_file)
    grants = load_tq_source_use_grants(args.grant_file)
    pilot = RamResearchPilot(
        EventQuoteJournal(args.journal),
        started_at=datetime.now(UTC),
        decision_interval_seconds=args.decision_interval_seconds,
        source_grant_refs={scope: grant.content_sha256 for grant in grants for scope in grant.varieties},
        max_contracts=len(args.symbols),
    )

    def on_quote(fact):
        result = pilot.observe(fact)
        if result is not None:
            result.pop("event", None)
            print(json.dumps(result, ensure_ascii=False), flush=True)

    try:
        count = stream_tq_research_quotes(
            tuple(args.symbols),
            grants=grants,
            on_quote=on_quote,
            on_status=lambda symbol, status: print(
                json.dumps(
                    {
                        "symbol": symbol,
                        "source_status": status,
                        "observed_at": datetime.now(UTC).isoformat(),
                    }
                ),
                flush=True,
            ),
            duration_seconds=args.duration_seconds,
            account=account,
            password=password,
        )
    except KeyboardInterrupt:
        print(json.dumps({"status": "STOPPED_BY_OPERATOR", "real_order_routing": False}), flush=True)
        return 0
    print(
        json.dumps(
            {
                "status": "BOUNDED_RESEARCH_RUN_COMPLETED",
                "ordinary_quotes_retained_on_disk": False,
                "accepted_updates": count,
                "real_order_routing": False,
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
