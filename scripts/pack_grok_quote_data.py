#!/usr/bin/env python3
"""Copy legacy quotes into compressed batches, dry run unless --apply."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from futures_agent_os.reference_market_data.quote_pack_migration import migrate_quote_files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=10000)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--remove-source", action="store_true", help="remove each source only after committed exact readback"
    )
    args = parser.parse_args()
    report = migrate_quote_files(
        args.root,
        apply=args.apply,
        remove_source=args.remove_source,
        limit=args.limit,
        progress=lambda value: print(json.dumps(asdict(value)), flush=True),
    )
    print(json.dumps(asdict(report), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
