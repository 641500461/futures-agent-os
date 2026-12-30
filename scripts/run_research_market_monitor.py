#!/usr/bin/env python3
"""Observe eight explicitly allocated markets locally; no models or order owners."""

from __future__ import annotations

import argparse
import fcntl
from datetime import UTC, datetime
import json
from pathlib import Path
import signal
from threading import Event, Thread

from futures_agent_os.adapters.research_market_monitor import ResearchMarketMonitor, local_watch_cutoff
from futures_agent_os.adapters.tqsdk_quotes import load_tq_credentials
from futures_agent_os.adapters.tqsdk_ram_stream import stream_tq_research_quotes
from futures_agent_os.adapters.tqsdk_readiness import load_tq_source_use_grants


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--credentials-file", required=True, type=Path)
    parser.add_argument("--grant-file", required=True, type=Path)
    parser.add_argument("--state-directory", required=True, type=Path)
    parser.add_argument("--duration-seconds", type=float)
    args = parser.parse_args()
    stop = Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    args.state_directory.mkdir(parents=True, exist_ok=True)
    # Hold for process lifetime; a second monitor cannot overwrite this state.
    lock = (args.state_directory / "monitor.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("RESEARCH_MONITOR_ALREADY_RUNNING") from None
    monitor = ResearchMarketMonitor(
        json.loads(args.config.read_text()), args.state_directory, started_at=datetime.now(UTC)
    )
    cutoff = local_watch_cutoff(datetime.now(UTC))
    if cutoff is None:
        monitor.write_health(datetime.now(UTC), status="QUIET_HOURS")
        return 0
    account, password = load_tq_credentials(args.credentials_file)
    grants = load_tq_source_use_grants(args.grant_file)

    def heartbeat():
        while not stop.wait(10):
            monitor.write_health(datetime.now(UTC))

    worker = Thread(target=heartbeat, name="research-monitor-health", daemon=True)
    worker.start()
    try:
        stream_tq_research_quotes(
            tuple(monitor.allocations),
            grants=grants,
            on_quote=monitor.observe,
            on_status=lambda symbol, status: monitor.source_status(symbol, status, datetime.now(UTC)),
            should_stop=lambda: stop.is_set() or datetime.now(UTC) >= cutoff,
            duration_seconds=args.duration_seconds,
            account=account,
            password=password,
            retry_small_future_quotes=True,
            retain_source_evidence=False,
        )
    except Exception as error:
        stop.set()
        worker.join()
        monitor.write_health(datetime.now(UTC), status="FAILED:" + type(error).__name__)
        raise SystemExit("RESEARCH_MONITOR_FAILED:" + type(error).__name__) from None
    stop.set()
    worker.join()
    finished_at = datetime.now(UTC)
    monitor.write_health(finished_at, status="QUIET_HOURS" if finished_at >= cutoff else "STOPPED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
