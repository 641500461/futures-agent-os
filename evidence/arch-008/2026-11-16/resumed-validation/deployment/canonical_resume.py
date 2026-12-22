"""Pilot-only afternoon resume. Default check is forced READ ONLY / REPEATABLE READ.

Preparation/help performs no database/service action. Execute only after independent
review; current product SNAPSHOT artifacts, never an external quote probe, prove
both exact sources. This helper neither changes qualification nor grants authority.
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import plistlib
import re
from uuid import UUID

from sqlalchemy import create_engine, text

from futures_agent_os.adapters.grok_operator import OperatorPort, OperatorProcessor
from futures_agent_os.adapters.grok_service_control import CONTROL_LOCK_KEY, LaunchdServiceControl
from futures_agent_os.decision.producer_fence import lock_account
from futures_agent_os.agent_orchestration.scoped_activation import authority_cutoff

DIRECTORY = Path(__file__).resolve().parent
MANIFEST = json.loads((DIRECTORY / "resume-manifest.json").read_text())
ROOT = Path(MANIFEST["repository"])
STARTED = datetime.fromisoformat(MANIFEST["process_started_after"])
INSTRUMENTS = tuple(MANIFEST["instruments"])


class ResumeGuardError(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise ResumeGuardError(code)


def stamp(value):
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    require(result.tzinfo is not None, "NAIVE_TIMESTAMP")
    return result.astimezone(UTC)


def fresh(value, now):
    value = stamp(value)
    require(0 <= (now - value).total_seconds() <= 30, "STALE_OR_FUTURE_SOURCE_TIME")
    return value


def validate_source(row, instrument, now):
    """Validate the actual retained run/artifact representation, without DB mocks."""
    now = stamp(now)
    require(instrument in INSTRUMENTS, "UNEXPECTED_INSTRUMENT")
    require(row["kind"] == "SNAPSHOT", "NOT_PRODUCT_SNAPSHOT")
    require(row["trigger_origin"] in {"SCHEDULE", "MARKET"}, "MAINTENANCE_NOT_CURRENT_SOURCE")
    require(STARTED <= stamp(row["created_at"]) <= now, "OLD_PROCESS_OR_FUTURE_RUN")
    fresh(row["recorded_at"], now)
    p, s, claim = row["trigger_payload"], row["content"], row["claim"]
    for value in (p, s):
        require(
            value["account_id"] in {MANIFEST["account_id"], "simulation_account_" + MANIFEST["account_id"]},
            "WRONG_SOURCE_ACCOUNT",
        )
        require(
            value["decision_scope"] == MANIFEST["scope"] and value["instrument"] == instrument,
            "WRONG_SOURCE_SCOPE_OR_INSTRUMENT",
        )
        require(value["trading_date"] == "2026-11-16", "WRONG_TRADING_DATE")
        require(
            stamp(value["phase_start"]) == stamp(MANIFEST["phase_start"])
            and stamp(value["phase_end"]) == stamp(MANIFEST["phase_end"]),
            "WRONG_ACTUAL_AFTERNOON_PHASE",
        )
        require(stamp(value["phase_start"]) <= now < stamp(value["phase_end"]), "SOURCE_PHASE_NOT_ACTIVE")
        require(
            value.get("calendar_assumption") is None
            and value.get("calendar_source_ref", "").startswith("tqsdk:quote:observed-source-periods-v2:"),
            "ACTUAL_CALENDAR_SOURCE_REQUIRED",
        )
    require(p["session"] == s["session"], "SESSION_MISMATCH")
    require(
        claim
        == {
            "account_id": MANIFEST["account_id"],
            "decision_scope": MANIFEST["scope"],
            "producer_id": "internal-main",
            "generation": 5,
            "config_version": MANIFEST["config_version"],
        },
        "WRONG_PRODUCT_PRODUCER_CLAIM",
    )
    require(
        s["source"] == "qualified_ram_q4_bid_ask_quotes"
        and s["quality_level"] == "Q4_EXECUTION"
        and s["expired"] is False,
        "SOURCE_NOT_CURRENT_QUALIFIED_RAM_Q4",
    )
    cutoff = fresh(s["snapshot_at"], now)
    require(stamp(row["created_at"]) <= cutoff <= stamp(row["recorded_at"]), "SOURCE_MATERIALIZATION_ORDER")
    read = s["source_read_snapshot"]
    require(
        read["isolation"] == "REPEATABLE_READ_READ_ONLY"
        and stamp(read["cutoff"]) == cutoff
        and cutoff <= fresh(read["materialized_at"], now) <= stamp(row["recorded_at"])
        and bool(read["mvcc_snapshot"]),
        "SOURCE_READ_PROVENANCE_INVALID",
    )
    quotes = s["quote_records"]
    require(isinstance(quotes, list) and len(quotes) == 1, "EXPECTED_CURRENT_PRODUCT_QUOTE")
    quote = quotes[0]
    times = {k: fresh(quote[k], now) for k in ("event_time", "as_of", "available_time", "processed_at")}
    require(
        stamp(s["phase_start"]) <= times["event_time"] <= times["available_time"] <= times["processed_at"] <= cutoff
        and times["event_time"] <= times["as_of"] <= cutoff,
        "QUOTE_TEMPORAL_LINEAGE_INVALID",
    )
    bid, ask, bid_size, ask_size = [Decimal(quote[k]) for k in ("bid_price", "ask_price", "bid_size", "ask_size")]
    require(
        all(v.is_finite() and v > 0 for v in (bid, ask, bid_size, ask_size))
        and bid <= ask
        and all(v == v.to_integral_value() for v in (bid_size, ask_size)),
        "INVALID_BID_ASK_OR_SIZE",
    )
    require(
        bool(quote["snapshot_id"])
        and quote["source_ref"] == "tqsdk:quote:v1"
        and all(re.fullmatch(r"[0-9a-f]{64}", quote[k]) for k in ("snapshot_sha256", "observation_sha256")),
        "QUOTE_SOURCE_REFERENCE_INVALID",
    )
    return {
        "instrument": instrument,
        "run_id": str(row["run_id"]),
        "artifact_sha256": row["content_sha256"],
        "snapshot_id": quote["snapshot_id"],
        "event_time": quote["event_time"],
        "snapshot_at": s["snapshot_at"],
    }


def validate_pair(rows, now):
    require(
        len(rows) == 2 and {r["content"]["instrument"] for r in rows} == set(INSTRUMENTS), "BOTH_EXACT_SOURCES_REQUIRED"
    )
    return [
        validate_source(next(r for r in rows if r["content"]["instrument"] == instrument), instrument, now)
        for instrument in INSTRUMENTS
    ]


def static_identity():
    for relative, expected in MANIFEST["source_hashes"].items():
        require(hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() == expected, "PINNED_RUNTIME_FILE_CHANGED")
    plist = Path(MANIFEST["plist"])
    require(hashlib.sha256(plist.read_bytes()).hexdigest() == MANIFEST["plist_sha256"], "PLIST_CHANGED")
    data = plistlib.loads(plist.read_bytes())
    require(
        data["Label"] == MANIFEST["label"] and data["ProgramArguments"] == MANIFEST["program_arguments"],
        "WRONG_PILOT_PROCESS_BINDING",
    )
    state = LaunchdServiceControl(label=MANIFEST["label"], plist=plist).status()
    require(state["running"] and state["pid"] == MANIFEST["pid"], "EXPECTED_CURRENT_PID_REQUIRED")
    return state


def select(connection, sql, **params):
    require(sql.lstrip().upper().startswith("SELECT"), "SELECT_ONLY")
    return [dict(r) for r in connection.execute(text(sql), params).mappings()]


def validate_control(control):
    require(not control["fenced"], "UNKNOWN_FENCE_PRESENT")
    require(
        (control["paused"] and control["request_id"] == MANIFEST["pause_request"])
        or (not control["paused"] and control["request_id"] == MANIFEST["resume_request"]),
        "LATER_OR_UNEXPECTED_CONTROL_REQUEST",
    )


def identity(connection, now):
    require(select(connection, "SELECT current_database() name")[0]["name"] == "fao_maint003_pilot", "WRONG_DATABASE")
    account = select(connection, "SELECT account_id FROM fao.grok_simulation_account WHERE singleton")[0]["account_id"]
    require(account == UUID(MANIFEST["account_id"]), "WRONG_ACCOUNT")
    producer = select(
        connection,
        "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id=:id AND decision_scope=:scope",
        id=account,
        scope=MANIFEST["scope"],
    )
    require(
        producer
        == [
            {
                "producer_id": "internal-main",
                "generation": 5,
                "state": "ACTIVE",
                "config_version": MANIFEST["config_version"],
            }
        ],
        "CURRENT_PRODUCER_CHANGED",
    )
    mode = select(
        connection,
        "SELECT version,account_id,mode,binding_status,run_versions_sha256,expires_at FROM fao.autonomy_mode_binding WHERE binding_id=:id ORDER BY version DESC LIMIT 1",
        id=UUID(MANIFEST["binding_id"]),
    )
    require(
        len(mode) == 1
        and mode[0]["version"] == 3
        and mode[0]["account_id"] == account
        and mode[0]["mode"] == "AUTONOMOUS_SIMULATION"
        and mode[0]["binding_status"] == "ACTIVE"
        and mode[0]["run_versions_sha256"] == MANIFEST["bundle"]
        and mode[0]["expires_at"] > now,
        "MODE_BINDING_CHANGED_OR_EXPIRED",
    )
    control = select(
        connection,
        "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton",
    )[0]
    validate_control(control)
    counts = select(
        connection,
        "SELECT (SELECT count(*) FROM fao.grok_simulation_lot) lots,(SELECT count(*) FROM fao.grok_simulation_order WHERE status IN ('WORKING','PARTIALLY_FILLED')) working",
    )[0]
    require(counts == {"lots": 0, "working": 0}, "FLAT_ZERO_WORKING_REQUIRED")
    config = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    authority = authority_cutoff(connection, config, stamp(MANIFEST["phase_end"]), now, MANIFEST["bundle"])
    return {"producer": producer, "mode": mode, "control": control, "flat": counts, "authority": authority}


def current_sources(connection):
    # Rank the newest ordinary product snapshot per contract; never search older
    # artifacts until one happens to pass the freshness parser.
    return select(
        connection,
        """SELECT * FROM (
        SELECT r.run_id,r.created_at,r.trigger_origin,r.trigger_payload,
               a.kind,a.recorded_at,a.content_sha256,a.content,
               pc.content->'producer_claim' claim,
               row_number() OVER (PARTITION BY r.trigger_payload->>'instrument' ORDER BY r.created_at DESC,a.recorded_at DESC,r.run_id DESC) recency
        FROM agent_checkpoint.v3_autonomy_workflow_run r
        JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='SNAPSHOT'
        JOIN agent_shadow.expert_trace pc ON pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim'
        WHERE r.created_at>=:since AND r.trigger_origin IN ('SCHEDULE','MARKET')
          AND r.trigger_payload->>'account_id' IN (:account,:typed)
          AND r.trigger_payload->>'decision_scope'=:scope
          AND r.trigger_payload->>'instrument' IN ('DCE.LH2701','DCE.I2701')
          AND pc.content->'producer_claim'->>'account_id'=:account
          AND pc.content->'producer_claim'->>'decision_scope'=:scope
          AND pc.content->'producer_claim'->>'producer_id'='internal-main'
          AND pc.content->'producer_claim'->>'config_version'=:config
          AND pc.content->'producer_claim'->>'generation'='5'
        ) sources WHERE recency=1 ORDER BY content->>'instrument'""",
        since=STARTED,
        account=MANIFEST["account_id"],
        typed="simulation_account_" + MANIFEST["account_id"],
        scope=MANIFEST["scope"],
        config=MANIFEST["config_version"],
    )


def source_read(connection, execute):
    if execute:
        # Existing checkpoint read role; business-owner locks remain held by
        # this same transaction while reading fixed SELECT-only source SQL.
        connection.execute(text("SET LOCAL ROLE fao_agent_worker"))
    result = current_sources(connection)
    if execute:
        connection.execute(text("SET LOCAL ROLE fao_business_owner"))
    return result


def database_now(connection):
    return select(connection, "SELECT clock_timestamp() now")[0]["now"]


def save_proof(mode, proof):
    path = DIRECTORY / ("resume-" + mode + "-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f") + ".json")
    path.write_text(json.dumps(proof, default=str, indent=2) + "\n")
    return str(path)


def consume_exact_resume(connection, control):
    validate_control(control)
    request = MANIFEST["resume_request"]
    connection.execute(text("LOCK TABLE fao.grok_operator_command IN SHARE ROW EXCLUSIVE MODE"))
    pending = select(connection, "SELECT request_id FROM fao.grok_operator_command WHERE status='PENDING'")
    require(not pending or pending == [{"request_id": request}], "UNRELATED_PENDING_COMMAND")
    existing = select(
        connection, "SELECT command,payload,status FROM fao.grok_operator_command WHERE request_id=:id", id=request
    )
    if not control["paused"]:
        require(
            existing == [{"command": "resume", "payload": {}, "status": "COMPLETED"}], "RESUME_REPLAY_NOT_COMPLETED"
        )
        return "ALREADY_COMPLETED_NO_NEW_EFFECT"
    require(
        not existing or existing == [{"command": "resume", "payload": {}, "status": "PENDING"}],
        "RESUME_REQUEST_ALREADY_USED",
    )
    connection.execute(text("SET LOCAL ROLE fao_runtime"))
    OperatorPort().submit(connection, "resume", request, {}, database_now(connection))
    connection.execute(text("SET LOCAL ROLE fao_business_owner"))
    require(OperatorProcessor().process_pending(connection, limit=1) == 1, "EXACT_RESUME_NOT_CONSUMED")
    require(
        select(connection, "SELECT status FROM fao.grok_operator_command WHERE request_id=:id", id=request)
        == [{"status": "COMPLETED"}],
        "CANONICAL_RESUME_FAILED",
    )
    return "COMPLETED"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument(
        "--check", action="store_true", help="default: forced read-only repeatable-read readiness proof"
    )
    choice.add_argument(
        "--execute-reviewed-resume",
        action="store_true",
        help="explicitly execute only the independently reviewed canonical resume",
    )
    args = parser.parse_args()
    execute = args.execute_reviewed_resume
    engine = create_engine(MANIFEST["db_url"], pool_pre_ping=True)
    proof = {"mode": "execute" if execute else "check", "launchd": None, "eligible": False, "sources": []}
    try:
        proof["launchd"] = static_identity()
        with engine.connect() as c:
            if execute:
                c.execute(text("SELECT pg_advisory_lock(:key)"), {"key": CONTROL_LOCK_KEY})
                c.commit()
            try:
                with c.begin():
                    if not execute:
                        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
                    else:
                        c.execute(text("SET LOCAL ROLE fao_business_owner"))
                    c.execute(text("SET LOCAL statement_timeout='10s'"))
                    c.execute(text("SET LOCAL lock_timeout='5s'"))
                    settings = select(
                        c,
                        "SELECT current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation,current_user role",
                    )[0]
                    proof["settings"] = settings
                    if not execute:
                        require(
                            settings["read_only"] == "on" and settings["isolation"] == "repeatable read",
                            "READONLY_RR_REQUIRED",
                        )
                    else:
                        lock_account(c, UUID(MANIFEST["account_id"]))
                    now = database_now(c)
                    proof["observed_at"] = now
                    proof["identity"] = identity(c, now)
                    proof["sources"] = source_read(c, execute)
                    proof["source_summary"] = validate_pair(proof["sources"], now)
                    static_identity()
                    # Revalidate clocks after all potentially blocking reads.
                    validate_pair(proof["sources"], database_now(c))
                    proof["eligible"] = True
                    if execute:
                        # Persist real product sources before any resume mutation.
                        proof["pre_write_proof"] = save_proof("execute-source", proof)
                        proof["canonical_result"] = consume_exact_resume(c, proof["identity"]["control"])
                        final = select(
                            c,
                            "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton",
                        )[0]
                        require(
                            final == {"paused": False, "fenced": False, "request_id": MANIFEST["resume_request"]},
                            "CANONICAL_CONTROL_READBACK_FAILED",
                        )
                        validate_pair(proof["sources"], database_now(c))
                        proof["readback"] = final
            finally:
                if execute:
                    c.rollback()
                    c.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": CONTROL_LOCK_KEY})
                    c.commit()
    except Exception as error:
        proof["eligible"] = False
        proof["error_type"] = type(error).__name__
        if isinstance(error, ResumeGuardError):
            proof["blocker"] = str(error)
        path = save_proof("failed", proof)
        print(
            json.dumps(
                {"status": "REFUSED", "error_type": proof["error_type"], "blocker": proof.get("blocker"), "proof": path}
            )
        )
        return 1
    finally:
        engine.dispose()
    path = save_proof("completed" if execute else "check", proof)
    print(json.dumps({"status": "COMPLETED" if execute else "CHECK_PASSED_NO_MUTATION", "proof": path}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
