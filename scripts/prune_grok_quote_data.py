#!/usr/bin/env python3
"""Prune the local Grok Tq quote cache; dry run unless --apply is given."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import sys

from futures_agent_os.reference_market_data.tq_retention import retain_tq_quote_data


LIVE_ROOT = Path("/Users/qiu/work/futures-agent-os/.runtime/grok-tq-data")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=LIVE_ROOT)
    parser.add_argument("--retention-days", type=int, default=7)
    parser.add_argument("--progress-every", type=int, default=10000)
    parser.add_argument("--apply", action="store_true", help="delete eligible files; default is dry run")
    args = parser.parse_args(argv)
    if args.apply and (args.root.is_symlink() or args.root.resolve() != LIVE_ROOT.resolve()):
        parser.error("--apply is allowed only for the exact grok-tq-data root")
    try:
        report = retain_tq_quote_data(
            args.root,
            now=datetime.now(UTC),
            retention_days=args.retention_days,
            apply=args.apply,
            progress_every=args.progress_every,
        )
    except (OSError, ValueError) as error:
        print(f"prune-grok-quote-data: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report.to_dict(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
