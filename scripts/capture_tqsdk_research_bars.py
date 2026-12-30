"""Grant-gated exact-contract research bars; no production configuration changes.

Default process watchdog includes SDK startup/login/serial initialization. Source
use must be explicitly recorded before any login. Publishing uses a caller-selected
DB after all immutable files are committed; no order/control/authority operation.
"""

from __future__ import annotations
import argparse
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from sqlalchemy import create_engine
from futures_agent_os.adapters.tqsdk_research_bars import (
    fetch_research_bars,
    store_research_bars,
    publish_research_bars,
    validate_grant,
    store_daily_raw_inspection,
    normalize_bars,
)
from futures_agent_os.adapters.tqsdk_calendar_release import load_tq_trading_calendar
from futures_agent_os.adapters.tqsdk_instrument_config import parse_instrument, research_registry
from futures_agent_os.shared_kernel import EntityId, Price, RecordedAt
from futures_agent_os.reference_market_data import DatasetLayer, LocalFileDataStore


def load_contract_calendar(path: Path, expected_sha256: str, now: datetime, *, instrument: str):
    target = parse_instrument(instrument)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("EXACT_PINNED_CALENDAR_REQUIRED")
    value = json.loads(raw)
    # Scope the already verified source release, never rewrite the installed pin
    # or load unrelated product schedules through the requested identity mapping.
    value["schedules"] = [s for s in value["schedules"] if s["variety"] == target.variety.reference_id]
    value["closures"] = [c for c in value["closures"] if c["exchange"] == target.exchange.value]
    value["reference_events"] = [e for e in value["reference_events"] if e["exchange"] == target.exchange.value]
    with tempfile.TemporaryDirectory(prefix="arch008-bar-calendar-") as temporary:
        scoped = Path(temporary) / "calendar.json"
        scoped.write_text(json.dumps(value))
        return load_tq_trading_calendar(
            scoped,
            instrument_registry=research_registry(target, RecordedAt.from_datetime(now)),
            as_of=RecordedAt.from_datetime(now),
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-unchanged-dataset", help="Prior immutable acquisition; skip identical closed bars before storage"
    )
    parser.add_argument("--instrument", help="Canonical exact contract; must match grant and reference")
    parser.add_argument("--grant-file", type=Path, required=True)
    parser.add_argument("--credentials-file", type=Path, required=True)
    parser.add_argument(
        "--reference-file",
        type=Path,
        required=True,
        help="Reviewed exact instrument/tick/reference_ref/acquired_at JSON, not an execution rule",
    )
    parser.add_argument("--calendar-file", type=Path, required=True)
    parser.add_argument("--calendar-sha256", required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--database-url", help="Explicit research publication DB; no other tables written")
    parser.add_argument(
        "--no-publish",
        action="store_true",
        help="Capture local research files only; no database connection or publication",
    )
    parser.add_argument(
        "--inspect-daily-raw-only",
        action="store_true",
        help="Uninterpreted native daily labels/fields only; requires86400,<=10rows,no-publish; never final or decision data",
    )
    parser.add_argument("--data-length", type=int, default=201)
    parser.add_argument("--duration-seconds", type=int, default=60)
    parser.add_argument("--timeout-seconds", type=int, default=30)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    stage = "SOURCE_GRANT"
    try:
        grant = json.loads(args.grant_file.read_text())
        now = datetime.now(UTC)
        validate_grant(grant, now)
        if bool(args.database_url) == args.no_publish:
            raise ValueError("EXPLICIT_PUBLICATION_OR_NO_PUBLISH_REQUIRED")
        if args.inspect_daily_raw_only and (
            not args.no_publish
            or args.database_url
            or args.duration_seconds != 86400
            or not 3 <= args.data_length <= 10
            or args.timeout_seconds > 30
        ):
            raise ValueError("DAILY_RAW_INSPECTION_REQUIRES_NO_SQL_AND_STRICT_BOUNDS")
        if not 5 <= args.timeout_seconds <= 120:
            raise ValueError("BOUNDED_WATCHDOG_REQUIRED")
        stage = "RESEARCH_REFERENCE"
        ref = json.loads(args.reference_file.read_text())
        if (
            set(ref) != {"instrument", "tick_size", "reference_ref", "acquired_at"}
            or (args.instrument is not None and ref["instrument"] != args.instrument)
            or not ref["reference_ref"]
            or RecordedAt.parse(ref["acquired_at"]).value > now
        ):
            raise ValueError("EXACT_VISIBLE_RESEARCH_REFERENCE_REQUIRED")
        instrument = parse_instrument(ref["instrument"])
        validate_grant(grant, now, instrument=instrument.reference_id)
        tick = Price(**ref["tick_size"])
        stage = "PINNED_CONTRACT_CALENDAR"
        calendar = load_contract_calendar(
            args.calendar_file, args.calendar_sha256, now, instrument=instrument.reference_id
        )
        varieties = {
            schedule.variety
            for schedule in calendar.schedules
            if schedule.variety.reference_id == instrument.variety.reference_id
        }
        if len(varieties) != 1:
            raise ValueError("EXACT_CONTRACT_CALENDAR_REQUIRED")
        # Keep the calendar registry target identity, including its reviewed name.
        instrument = type(instrument)(next(iter(varieties)), instrument.delivery_code)
        if not args.worker:
            stage = "BOUNDED_SOURCE_WORKER"
            # Never echo child stdout/stderr (SDK failures may contain account information).
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:], "--worker"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=args.timeout_seconds,
                text=True,
            )
            output = json.loads(result.stdout.strip().splitlines()[-1])
            if result.returncode:
                # Only this CLI-generated diagnostic envelope is forwarded, never SDK text.
                safe = {key: output[key] for key in ("status", "reason", "stage", "error_type") if key in output}
                print(json.dumps(safe))
                return 1
            print(json.dumps(output))
            return 0
        stage = "SOURCE_FETCH"
        rows, acquired = fetch_research_bars(
            grant=grant,
            instrument=instrument.reference_id,
            credentials_file=args.credentials_file,
            data_length=args.data_length,
            duration_seconds=args.duration_seconds,
            inspection_daily=args.inspect_daily_raw_only,
        )
        if args.inspect_daily_raw_only:
            stage = "DAILY_RAW_INSPECTION_LOCAL_STORE"
            path = store_daily_raw_inspection(
                rows,
                grant=grant,
                root=args.root,
                acquired_at=acquired,
                calendar_source_sha256=args.calendar_sha256,
                calendar=calendar,
            )
            print(
                json.dumps(
                    {
                        "status": "DAILY_RAW_INSPECTION_ONLY",
                        "private_output": str(path),
                        "acquired_at": acquired.isoformat(),
                        "normalized": False,
                        "closed_bar_claim": False,
                        "decision_eligible": False,
                        "sql_publication": False,
                    }
                )
            )
            return 0
        stage = "BAR_VALIDATION_AND_LOCAL_STORE"
        if args.skip_unchanged_dataset:
            prior = LocalFileDataStore(args.root, DatasetLayer.NORMALIZED_PIT).get(
                EntityId.parse(args.skip_unchanged_dataset)
            )
            previous = json.loads(prior.content)
            if (
                prior.manifest.instrument_universe != (instrument.reference_id,)
                or previous["instrument"] != instrument.reference_id
                or previous["duration_seconds"] != args.duration_seconds
            ):
                raise ValueError("UNCHANGED_BAR_COMPARISON_SCOPE_MISMATCH")
            current_bars = normalize_bars(
                rows,
                instrument=instrument,
                tick=tick,
                calendar=calendar,
                acquired_at=acquired,
                duration_seconds=args.duration_seconds,
            )
            if (
                previous["bars"] == current_bars
                and previous["grant_sha256"] == validate_grant(grant, acquired, instrument=instrument.reference_id)
                and previous["calendar_sha256"] == calendar.expected_content_sha256
                and previous["reference_ref"] == ref["reference_ref"]
                and previous["tick"] == tick.to_dict()
            ):
                print(
                    json.dumps(
                        {
                            "status": "UNCHANGED_CLOSED_RESEARCH_BARS",
                            "dataset_id": str(prior.manifest.dataset_id),
                            "acquired_at": acquired.isoformat(),
                            "execution_authority": False,
                        }
                    )
                )
                return 0
        manifest = store_research_bars(
            rows,
            instrument=instrument,
            tick=tick,
            reference_ref=ref["reference_ref"],
            calendar=calendar,
            grant=grant,
            root=args.root,
            acquired_at=acquired,
            ingested_at=datetime.now(UTC),
            duration_seconds=args.duration_seconds,
            calendar_source_sha256=args.calendar_sha256,
        )
        if not args.no_publish:
            stage = "CANONICAL_PUBLICATION"
            engine = create_engine(args.database_url)
            try:
                with engine.begin() as connection:
                    publish_research_bars(connection, args.root, manifest)
            finally:
                engine.dispose()
        print(
            json.dumps(
                {
                    "status": "RESEARCH_BARS_CAPTURED_NOT_PUBLISHED" if args.no_publish else "RESEARCH_BARS_PUBLISHED",
                    "dataset_id": str(manifest.dataset_id),
                    "purpose": "RESEARCH",
                    "quality": "Q2_RESEARCH",
                    "execution_authority": False,
                    "acquired_at": acquired.isoformat(),
                }
            )
        )
        return 0
    except subprocess.TimeoutExpired:
        print(json.dumps({"status": "FAILED_CLOSED", "reason": "BAR_CAPTURE_TIMEOUT"}))
        return 1
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "FAILED_CLOSED",
                    "reason": "BAR_SOURCE_OR_VALIDATION_FAILED",
                    "stage": stage,
                    "error_type": type(error).__name__,
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
