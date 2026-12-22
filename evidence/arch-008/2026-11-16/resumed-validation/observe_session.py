"""Bounded read-only continuation of the reviewed LH/I natural-run observer."""

from datetime import UTC, datetime
from pathlib import Path
import argparse
import fcntl
import hashlib
import importlib.util
import json
import time

from sqlalchemy import create_engine

ROOT = Path(__file__).resolve().parents[4]
BASE = Path(__file__).resolve().parent
ORIGINAL = ROOT / "evidence/arch-008/2026-11-12/natural-decoupling-verification/observer.py"
HARD_STOP = datetime.fromisoformat("2026-11-16T07:10:00+00:00")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--since", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--watch", action="store_true")
    args = parser.parse_args()
    spec = importlib.util.spec_from_file_location("reviewed_lh_i_observer", ORIGINAL)
    observer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(observer)
    plan = json.loads(args.baseline.read_text())
    baseline, since = plan["baseline"], observer.stamp(args.since)
    assert baseline["scope"] == "main-lh-i-simulation"
    assert set(baseline["instruments"]) == {"DCE.LH2701", "DCE.I2701"}
    assert since < HARD_STOP
    assert datetime.now(UTC).date().isoformat() == "2026-11-16"
    args.output.mkdir(parents=True, exist_ok=True)
    lock = (args.output / "observer.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    session = {
        "baseline": baseline,
        "source_release": plan["source_release"],
        "since": since.isoformat(),
        "until": HARD_STOP.isoformat(),
        "poll_seconds": 60,
        "mode": "NATURAL_SOURCE_READ_ONLY_NO_MANUAL_TRIGGER",
    }
    session_file = args.output / "session.json"
    if session_file.exists():
        assert json.loads(session_file.read_text()) == session
    else:
        session_file.write_text(observer.encode(session) + "\n")
    engine = create_engine(
        "postgresql+psycopg://qiu@/fao_maint003_pilot?host=/tmp",
        connect_args={"options": observer.OPTIONS},
        pool_pre_ping=True,
    )
    previous, matured, failed, errors = None, set(), set(), 0
    try:
        while datetime.now(UTC) < HARD_STOP:
            if sum(p.stat().st_size for p in args.output.rglob("*") if p.is_file()) >= observer.MAX_BYTES:
                print(observer.encode({"event": "BYTE_BOUND_STOP"}), flush=True)
                break
            try:
                for path, expected in plan["source_release"]["source_hashes"].items():
                    assert hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == expected
                row = observer.sample(engine, baseline, since)
                raw_runs = row["runs"]
                provenance = {
                    str(run["run_id"]): {
                        "origin": run["trigger_origin"],
                        "scheduled_for": run["trigger_payload"].get("scheduled_for"),
                        "local_deadline_roles": [
                            trace["task_key"]
                            for trace in run["traces"]
                            if trace["content"].get("timeout_classification") == "LOCAL_TRANSPORT_TIMER"
                        ],
                    }
                    for run in raw_runs
                }
                row = observer.persist(row, baseline, args.output)
                errors = 0
                state = {key: row[key] for key in ("producer", "mode", "control", "economic_findings")}
                if state != previous:
                    print(observer.encode({"event": "STATE_CHANGE", **state}), flush=True)
                    previous = state
                for analysis in row["analyses"]:
                    ident = analysis["run_id"]
                    if analysis["maturity_candidate"] and ident not in matured:
                        print(
                            observer.encode({"event": "NEW_MATURE_RUN", **analysis, **provenance[ident]}),
                            flush=True,
                        )
                        matured.add(ident)
                    for failure in analysis["failures"]:
                        key = (ident, failure["role"], failure["failure_code"])
                        if key not in failed:
                            print(
                                observer.encode(
                                    {"event": "NEW_MODEL_CALL_FAILURE", "run_id": ident, **failure, **provenance[ident]}
                                ),
                                flush=True,
                            )
                            failed.add(key)
            except Exception as error:
                errors += 1
                record = {
                    "event": "OBSERVATION_ERROR",
                    "at": datetime.now(UTC).isoformat(),
                    "error_type": type(error).__name__,
                    "consecutive_errors": errors,
                }
                with (args.output / "audit.jsonl").open("a") as stream:
                    stream.write(observer.encode(record) + "\n")
                print(observer.encode(record), flush=True)
                if errors >= 3:
                    break
            if not args.watch:
                break
            time.sleep(min(60, max(0, (HARD_STOP - datetime.now(UTC)).total_seconds())))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
