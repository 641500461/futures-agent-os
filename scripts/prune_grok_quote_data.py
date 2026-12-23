#!/usr/bin/env python3
"""Prune the local Grok Tq quote cache. Only an opted-in local maintenance pass also checks closed weeks."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import subprocess
import sys

from futures_agent_os.reference_market_data.tq_retention import retain_tq_quote_data


LIVE_ROOT = Path("/Users/qiu/work/futures-agent-os/.runtime/grok-tq-data")
PROJECT = Path(__file__).resolve().parents[1]
WEEKLY = PROJECT / ".runtime" / "arch008-weekly"


def check_closed_weeks() -> None:
    """The existing daily maintenance process supplies the clock. This stage never prunes data."""
    if not (WEEKLY / "enabled.json").is_file() or (WEEKLY / "PAUSE").exists():
        return
    script = PROJECT / "evidence/arch-008/2026-12-23/specialized/weekly.py"
    env = {
        name: os.environ[name]
        for name in ("HOME", "USER", "PATH", "TMPDIR", "LANG", "LC_ALL", "SSL_CERT_FILE", "SSL_CERT_DIR")
        if name in os.environ
    }
    env.update(PYTHONPATH=str(PROJECT / "src"), PYTHONDONTWRITEBYTECODE="1", PYTHON_CPU_COUNT="1", TZ="Asia/Shanghai")
    for key in (
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "MKL_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
        "NUMEXPR_NUM_THREADS",
    ):
        env[key] = "1"
    try:
        subprocess.run(
            [sys.executable, "-B", str(script), "--due"],
            cwd=PROJECT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=900,
        )
    except OSError, subprocess.SubprocessError:
        # Keep retention's JSON and return code independent. Never log SDK errors or the environment.
        print("Weekly research did not finish. Check the local arch008-weekly status.", file=sys.stderr)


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
    if (
        args.apply
        and args.root == LIVE_ROOT
        and args.retention_days == 7
        and PROJECT / ".runtime/grok-tq-data" == LIVE_ROOT
    ):
        check_closed_weeks()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
