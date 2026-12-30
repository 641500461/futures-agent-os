"""Explicit in-project bounded research lane; default validates without effects.

Default mode verifies only. --qualify-synthetic explicitly calls the model with
synthetic input; --run-once/--serve require the separately qualified scoped
profile and activation before provider/model access or research publication.
"""

from __future__ import annotations
import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import time
from sqlalchemy import create_engine
from futures_agent_os.agent_orchestration.research_refresh import (
    InstalledRefreshPorts,
    ResearchRefresh,
    read_json,
    qualify_research_profile,
    immutable_json,
)


def database_url_file(path):
    """Read one plain value, with no shell expansion, execution or env mutation."""
    values = []
    for line in Path(path).read_text().splitlines():
        value = line.strip()
        if not value or value.startswith("#") or "=" not in value:
            continue
        key, raw = value.split("=", 1)
        if key.strip() != "FAO_DATABASE_URL":
            continue
        raw = raw.strip()
        if raw[:1] in {'"', "'"}:
            if len(raw) < 2 or raw[-1] != raw[0]:
                raise ValueError("INVALID_DATABASE_ENV_FILE")
            raw = raw[1:-1]
        values.append(raw)
    if len(values) != 1 or not values[0]:
        raise ValueError("ONE_EXPLICIT_DATABASE_URL_REQUIRED")
    return values[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    database = parser.add_mutually_exclusive_group()
    database.add_argument("--database-url", help="Research/checkpoint DB; supply privately")
    database.add_argument(
        "--database-url-env",
        choices=["FAO_DATABASE_URL"],
        help="Read explicit existing launchd environment variable, never shell expansion",
    )
    database.add_argument(
        "--database-env-file",
        type=Path,
        help="Private plain env file; read only FAO_DATABASE_URL without shell expansion",
    )
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--run-once", action="store_true")
    modes.add_argument("--serve", action="store_true")
    modes.add_argument("--qualify-synthetic", action="store_true")
    parser.add_argument("--qualification-output", type=Path)
    parser.add_argument("--activation-file", type=Path)
    parser.add_argument("--manual-outcome", type=Path)
    args = parser.parse_args()
    if args.serve and args.manual_outcome:
        parser.error("manual outcome import is one-time --run-once only, never --serve")
    config = read_json(args.config)
    if args.qualify_synthetic:
        if not args.qualification_output or not args.activation_file:
            parser.error("synthetic qualification requires explicit NEW --qualification-output and --activation-file")
        if args.qualification_output.exists():
            parser.error("new immutable qualification output required")
        adapter = InstalledRefreshPorts(None, config)
        try:
            result = qualify_research_profile(
                adapter, read_json(args.activation_file), attempt_dir=args.qualification_output.with_suffix(".attempt")
            )
        except Exception as error:
            print(
                json.dumps(
                    {
                        "status": "QUALIFICATION_FAILED_CLOSED",
                        "error_type": type(error).__name__,
                        "private_attempt_path": str(args.qualification_output.with_suffix(".attempt")),
                    }
                )
            )
            return 1
        immutable_json(args.qualification_output, result)
        print(json.dumps({"status": "SYNTHETIC_QUALIFICATION_ONLY", "publication_allowed": False}))
        return 0
    if not args.run_once and not args.serve:
        adapter = InstalledRefreshPorts(None, config)
        adapter.qualification(datetime.now(UTC))
        adapter.calendar(datetime.now(UTC))
        print(
            json.dumps(
                {"status": "CONFIG_PROFILE_CALENDAR_VERIFIED_NO_CALLS_NO_SQL", "enabled": config.get("enabled") is True}
            )
        )
        return 0
    url = (
        database_url_file(args.database_env_file)
        if args.database_env_file
        else (os.environ.get(args.database_url_env) if args.database_url_env else args.database_url)
    )
    if not url:
        parser.error("explicit database URL or nonempty --database-url-env required for run modes")
    engine = create_engine(url)
    try:
        worker = ResearchRefresh(engine, InstalledRefreshPorts(engine, config).ports())
        while True:
            try:
                status = worker.tick(manual=read_json(args.manual_outcome) if args.manual_outcome else None)
                print(json.dumps({"status": status}), flush=True)
            except Exception as error:
                # Provider/credential/SQL error messages are never printed.
                print(json.dumps({"status": "FAILED_CLOSED", "error_type": type(error).__name__}), flush=True)
                if not args.serve:
                    return 1
            if not args.serve:
                return 0
            time.sleep(60)
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(json.dumps({"status": "FAILED_CLOSED", "error_type": type(error).__name__}))
        raise SystemExit(1)
