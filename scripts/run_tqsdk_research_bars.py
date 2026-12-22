"""Configured autonomous Q2 bar acquisition; launchd may supervise --serve.

Default verifies rights/references/pinned dated calendars without provider or SQL
access. Live run modes require an explicit private database environment file.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
import time

from sqlalchemy import create_engine
from futures_agent_os.shared_kernel import RecordedAt
from futures_agent_os.adapters.tqsdk_research_bar_worker import (
    BarWorker,
    preflight,
    read_json,
    singleton,
    validate_config,
)


def database_url_file(path: Path) -> str:
    values = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() != "FAO_DATABASE_URL":
            continue
        value = value.strip()
        if value[:1] in {"'", '"'}:
            if value[-1:] != value[:1] or len(value) < 2:
                raise ValueError("INVALID_DATABASE_ENV_FILE")
            value = value[1:-1]
        values.append(value)
    if len(values) != 1 or not values[0]:
        raise ValueError("ONE_EXPLICIT_DATABASE_URL_REQUIRED")
    return values[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--database-env-file", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--run-once", action="store_true")
    modes.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    config = read_json(args.config)
    validate_config(config, datetime.now(UTC), allow_expired=args.serve)
    if args.serve and datetime.now(UTC) >= RecordedAt.parse(config["effective_until"]).value:
        print(json.dumps({"status": "EXPIRED", "effective_until": config["effective_until"]}), flush=True)
        return 0
    if not (args.run_once or args.serve):
        for target in config["targets"]:
            preflight(target, datetime.now(UTC))
        print(json.dumps({"status": "CONFIG_VERIFIED_NO_PROVIDER_NO_SQL"}))
        return 0
    if not args.database_env_file:
        parser.error("run modes require --database-env-file")
    with singleton(Path(config["state_file"])):
        engine = create_engine(database_url_file(args.database_env_file))
        try:
            worker = BarWorker(config, engine)
            if args.serve:
                print(json.dumps({"status": "BAR_WORKER_STARTED", "target_count": len(config["targets"])}), flush=True)
            while True:
                # Reload reviewed file paths/pins to permit calendar rollover without
                # changing contract/period implementation or restarting this worker.
                refreshed = read_json(args.config)
                if refreshed.get("state_file") != config["state_file"] or refreshed.get("root") != config["root"]:
                    raise ValueError("BAR_WORKER_STORAGE_CHANGE_REQUIRES_RESTART")
                validate_config(refreshed, datetime.now(UTC), allow_expired=args.serve)
                if args.serve and datetime.now(UTC) >= RecordedAt.parse(refreshed["effective_until"]).value:
                    print(
                        json.dumps({"status": "EXPIRED", "effective_until": refreshed["effective_until"]}), flush=True
                    )
                    return 0
                worker.config = refreshed
                results = worker.tick(datetime.now(UTC))
                if not args.serve or any(
                    r["status"] in {"PUBLISHED", "RECOVERED_PUBLICATION", "FAILED_CLOSED"} for r in results
                ):
                    print(json.dumps({"status": "BAR_WORKER_TICK", "results": results}), flush=True)
                if not args.serve:
                    return int(any(r["status"] == "FAILED_CLOSED" for r in results))
                time.sleep(worker.config["poll_seconds"])
        finally:
            engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({"status": "FAILED_CLOSED", "error_type": type(error).__name__}), flush=True)
        raise SystemExit(1)
