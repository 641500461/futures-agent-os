"""Bounded SELECT-only evidence sampler. No business commands or provider calls."""

import argparse
from datetime import datetime, UTC
import hashlib
import fcntl
import json
import os
from pathlib import Path
import re
import time
from sqlalchemy import create_engine, text

BASE = Path(__file__).resolve().parent
START = datetime.fromisoformat("2026-11-03T20:55:00+08:00")
CLOSE = datetime.fromisoformat("2026-11-04T15:00:00+08:00")
STOP = datetime.fromisoformat("2026-11-04T15:10:00+08:00")
MAX_SAMPLES = 1800
MAX_BYTES = 64 * 1024 * 1024
MAX_ERRORS = 5
READ_ONLY_OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=10000 -c lock_timeout=2000"
QUERIES = {
    "service": "select status,started_at,heartbeat_at,last_quote_at from fao.grok_simulation_service",
    "producer": "select producer_id,generation,state,left(config_version,12) config_prefix,config_version=:config config_match from fao.arch_producer_binding where account_id=:account_uuid and decision_scope=:scope",
    "producer_count": "select count(*) from fao.arch_producer_binding where account_id=:account_uuid and decision_scope=:scope",
    "control": "select paused,stop_token is not null as stop_fence_present from fao.grok_operator_control",
    "quote": "select m.snapshot_id,m.instrument,m.trading_date,m.as_of,m.bid_price,m.ask_price,e.status,e.event_time,e.available_time,e.processed_at from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument=:instrument and e.status='CONSUMED' order by m.consume_seq desc limit 1",
    "context": "select payload-'snapshot_sha256' as context from fao.grok_operator_context_by_instrument where instrument=:instrument",
    "economics": "select cash,realized_pnl,fees,daily_trading_date from fao.grok_simulation_account where account_id=:account_uuid",
    "lots": "select count(*) count from fao.grok_simulation_lot where account_id=:account_uuid",
    "orders": "select count(*) count from fao.grok_simulation_order where account_id=:account_uuid",
    "open_outages": "select started_at,reason from fao.grok_simulation_outage where ended_at is null",
    "runs": "select run_id,trigger_origin,trigger_payload,run_status,current_stage,created_at,updated_at from agent_checkpoint.v3_autonomy_workflow_run where trigger_payload->>'account_id'=:account_id and trigger_payload->>'instrument'=:instrument and trigger_payload->>'decision_scope'=:scope and created_at>=:since order by created_at desc limit 12",
    "traces": "select t.run_id,t.task_key,t.recorded_at,t.content->>'status' status,t.content->>'implementation_kind' implementation_kind,t.content->>'deadline_exceeded' deadline_exceeded,t.content->>'timeout_classification' timeout_classification from agent_shadow.expert_trace t join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) where w.trigger_payload->>'account_id'=:account_id and w.trigger_payload->>'instrument'=:instrument and w.trigger_payload->>'decision_scope'=:scope and trigger_payload->>'decision_scope'=:scope and t.recorded_at>=:since order by t.recorded_at desc limit 48",
}


def classify(now):
    return (
        "PARTIAL_BEFORE_CANDIDATE"
        if now < START
        else "CANDIDATE_ENVELOPE_NOT_CERTIFIED"
        if now < CLOSE
        else "POST_CANDIDATE_CLOSE"
    )


def redact(value):
    return re.sub(r"[0-9a-f]{64}", lambda m: m.group()[:12] + "…", json.dumps(value, default=str, ensure_ascii=False))


def should_stop(now, count, size, errors):
    return now >= STOP or count >= MAX_SAMPLES or size >= MAX_BYTES or errors >= MAX_ERRORS


def sample(engine, cfg):
    params = dict(
        account_id=cfg["account_id"],
        account_uuid=cfg["account_id"].removeprefix("simulation_account_"),
        scope=cfg["decision_scope"],
        instrument=cfg["instrument"],
        config=cfg["config_version"],
        since="2026-11-03T00:00:00+08:00",
    )
    with engine.connect() as c:
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        assert c.execute(text("show transaction_read_only")).scalar_one() == "on"
        assert c.execute(text("show transaction_isolation")).scalar_one() == "repeatable read"
        now = c.execute(text("select transaction_timestamp()")).scalar_one()
        row = {
            "observed_at": now,
            "transaction_read_only": "on",
            "isolation": "repeatable read",
            "classification": classify(now),
        }
        for key, sql in QUERIES.items():
            row[key] = [dict(x) for x in c.execute(text(sql), params).mappings()]
        c.rollback()
    row["pin_matches"] = hashlib.sha256(Path(cfg["calendar_file"]).read_bytes()).hexdigest() == cfg["calendar_sha256"]
    row["readiness"] = "NOT_CERTIFIED_BY_COLLECTOR"
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    lock = (BASE / "collector.lock").open("a")
    try:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("collector already running")
    cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
    engine = create_engine(
        "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp", connect_args={"options": READ_ONLY_OPTIONS}
    )
    path = BASE / "samples.jsonl"
    status = BASE / "collector-status.json"
    count = sum(1 for _ in path.open()) if path.exists() else 0
    errors = 0
    prior = None
    while not should_stop(datetime.now(UTC), count, path.stat().st_size if path.exists() else 0, errors):
        try:
            row = sample(engine, cfg)
            now = row["observed_at"]
            row["gap_seconds"] = None if prior is None else (now - prior).total_seconds()
            prior = now
            errors = 0
        except Exception as exc:
            errors += 1
            row = {
                "observed_at": datetime.now(UTC),
                "classification": "SAMPLING_ERROR",
                "error_type": type(exc).__name__,
                "consecutive_errors": errors,
            }
        line = redact(row) + "\n"
        if len(line.encode()) > 256 * 1024:
            row = {"observed_at": datetime.now(UTC), "classification": "OVERSIZE_SAMPLE_GAP"}
            line = redact(row) + "\n"
            errors += 1
        if (path.stat().st_size if path.exists() else 0) + len(line.encode()) > MAX_BYTES:
            break
        with path.open("a") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        count += 1
        status.write_text(
            redact(
                {
                    "pid": os.getpid(),
                    "sample_count_total_file": count,
                    "last_sample_at": row["observed_at"],
                    "state": "ONE_SHOT_COMPLETE" if args.once else "RUNNING",
                    "stop_at": STOP,
                    "max_samples": MAX_SAMPLES,
                    "max_bytes": MAX_BYTES,
                    "consecutive_errors": errors,
                    "last_classification": row["classification"],
                    "no_sleep_prevention": True,
                    "no_auto_restart": True,
                    "task_acceptance": "PENDING",
                }
            )
            + "\n"
        )
        if args.once:
            return
        time.sleep(60)
    status.write_text(
        redact(
            {
                "pid": os.getpid(),
                "state": "STOPPED_BOUND_REACHED",
                "count": count,
                "errors": errors,
                "at": datetime.now(UTC),
                "task_acceptance": "PENDING",
            }
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
