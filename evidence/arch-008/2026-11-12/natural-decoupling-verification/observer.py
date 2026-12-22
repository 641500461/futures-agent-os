"""Bounded SELECT-only LH/I observer. Default one sample; --watch opts into 60s polling.

No model/API/service/owner invocation. Full run records are LOCAL_ONLY evidence.
The observer reports candidates for independent trace review, never ARCH-008 acceptance.
"""

from __future__ import annotations
import argparse
from datetime import UTC, datetime
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time

BASE = Path(__file__).resolve().parent
OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=10000 -c lock_timeout=2000"
MAX_BYTES = 128 * 1024 * 1024


def stamp(value):
    value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if value.tzinfo is None:
        raise ValueError("AWARE_TIMESTAMP_REQUIRED")
    return value.astimezone(UTC)


def encode(value):
    return json.dumps(value, default=str, sort_keys=True, ensure_ascii=False)


def matches(run, baseline):
    payload, claim = run["trigger_payload"], run["claim"]
    return (
        payload.get("account_id") in (baseline["account"], "simulation_account_" + baseline["account"])
        and payload.get("decision_scope") == baseline["scope"]
        and payload.get("instrument", "").upper() in baseline["instruments"]
        and all(
            str(claim.get(k)) == str(baseline[k])
            for k in ("account_id", "decision_scope", "producer_id", "config_version", "generation")
        )
    )


def natural(run):
    p = run["trigger_payload"]
    try:
        start, end, scheduled = (stamp(p[k]) for k in ("phase_start", "phase_end", "scheduled_for"))
        return (
            run["trigger_origin"] in ("SCHEDULE", "MARKET", "ACCOUNT", "SYSTEM")
            and bool(p.get("calendar_source_ref"))
            and bool(p.get("calendar_sha256"))
            and bool(p.get("trading_date"))
            and bool(p.get("session"))
            and start <= scheduled < end
            and start <= stamp(run["created_at"]) < end
            and not p.get("review_only")
        )
    except KeyError, TypeError, ValueError:
        return False


def classify_failure(code):
    if not code:
        return "UNKNOWN"
    value = str(code).upper()
    if any(k in value for k in ("PROVIDER", "TIMEOUT", "TRANSPORT", "TOKEN", "PROFILE_CHANGED")):
        return "PROVIDER_FAILURE"
    if any(k in value for k in ("CRITIC", "REQUIRED", "REVIEW", "BINDING")):
        return "REQUIRED_REVIEW_FAILURE"
    if any(k in value for k in ("STALE", "EXPIRED")):
        return "STALE_Q4_OR_PHASE"
    if "PLAN" in value:
        return "NO_COMPLETE_PLAN"
    if any(k in value for k in ("DATA", "RESEARCH", "WINDOW")):
        return "DATA_GAP"
    return "OTHER_EXPLICIT_FAILURE"


def inspect_run(run, baseline):
    if not matches(run, baseline) or not natural(run):
        return {"run_id": str(run["run_id"]), "eligible": False}
    artifacts = {a["kind"]: a["content"] for a in run["artifacts"]}
    snapshot, scan = artifacts.get("SNAPSHOT", {}), artifacts.get("OPPORTUNITY_SCAN", {})
    llm = [t for t in run["traces"] if t["content"].get("implementation_kind") == "LLM_PROVIDER"]
    completed = {
        t["task_key"] for t in llm if t["content"].get("status") == "COMPLETED" and not t["content"].get("failure_code")
    }
    assessment = scan.get("strategy_data_assessment")
    reasons = []
    if not isinstance(assessment, dict):
        assessment = {}
        reasons.append("ASSESSMENT_MISSING")
    binding = assessment.get("binding")
    expected = dict(
        baseline["strategy_binding"],
        scope={"instrument": run["trigger_payload"]["instrument"], "decision_scope": baseline["scope"]},
    )
    if binding != expected:
        reasons.append("EXACT_STRATEGY_BINDING_MISSING_OR_MISMATCH")
    required = assessment.get("required_roles")
    if not isinstance(required, list) or not set(baseline["mandatory_roles"]) <= set(required):
        reasons.append("REQUIRED_ROLES_MISSING")
    if assessment.get("status") != "DATA_SUFFICIENT" or assessment.get("gaps") != []:
        reasons.append("DATA_NOT_SUFFICIENT_OR_GAPS_UNKNOWN")
    window = snapshot.get("research_quote_window", {})
    records = window.get("records", [])
    # Reuse the deterministic contract validator, including exact phase, field,
    # PIT, same-day/session, minute adjacency, and 90s source freshness checks.
    try:
        from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry

        policy = json.loads((BASE.parent / "strategy-data-decoupling/release/execution-policy.json").read_text())
        if len(records) < 2 or snapshot.get("research_fields"):
            reasons.append("REAL_RAM_WINDOW_MISSING_OR_UNEXPECTED_FIELD_OVERRIDE")
        actual = StrategyDataRegistry.from_policy(policy).assess(expected, snapshot)
        if actual["status"] != "DATA_SUFFICIENT":
            reasons.append("SNAPSHOT_WINDOW_NOT_MATURE:" + ",".join(actual["gaps"]))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        reasons.append("WINDOW_VALIDATION_UNKNOWN:" + type(exc).__name__)
    analysis_chain_complete = {"main_select", "strategy", "main_synthesize"} <= completed
    review_gaps = []
    if not isinstance(required, list):
        review_gaps.append("REQUIRED_ROLES_UNKNOWN")
    elif not set(required) <= completed:
        review_gaps.append("REQUIRED_ROLES_NOT_COMPLETED:" + ",".join(sorted(set(required) - completed)))
    if not analysis_chain_complete:
        reasons.append("MAIN_STRATEGY_SYNTHESIS_NOT_COMPLETED")
    background = scan.get("background_research_outcome")
    if not isinstance(background, dict):
        reasons.append("BACKGROUND_GATING_UNKNOWN")
    elif any(item.get("gating") is not False for item in background.values()):
        reasons.append("BACKGROUND_GATING_NOT_FALSE")
    failures = [
        {
            "role": t["task_key"],
            "failure_code": t["content"].get("failure_code"),
            "category": classify_failure(t["content"].get("failure_code")),
        }
        for t in llm
        if t["content"].get("status") == "FAILED" or t["content"].get("failure_code")
    ]
    return dict(
        run_id=str(run["run_id"]),
        eligible=True,
        instrument=run["trigger_payload"]["instrument"],
        created_at=run["created_at"],
        phase_start=run["trigger_payload"]["phase_start"],
        phase_end=run["trigger_payload"]["phase_end"],
        trading_date=run["trigger_payload"]["trading_date"],
        real_llm_count=len(llm),
        completed_roles=sorted(completed),
        maturity_candidate=not reasons,
        analysis_chain_complete=analysis_chain_complete,
        candidate_review_ready=not review_gaps and not reasons,
        candidate_review_gaps=review_gaps,
        execution_readiness="NOT_CERTIFIED_BY_OBSERVER",
        gaps=reasons,
        assessment=assessment,
        background=background,
        sample_count=len(records),
        failures=failures,
        decision=scan.get("decision"),
        summary=scan.get("summary"),
        owner=scan.get("internal_runtime"),
        workflow_status=run["run_status"],
        interpretation="CANDIDATE_REQUIRES_INDEPENDENT_RAW_TRACE_REVIEW_NOT_ARCH008_COMPLETE",
    )


def economic_findings(row):
    findings = []
    if len(row.get("economics", [])) != 1:
        findings.append("ECONOMICS_UNKNOWN")
    else:
        a = row["economics"][0]
        try:
            delta = Decimal(str(a["cash"])) - (
                Decimal(str(a["initial_cash"])) + Decimal(str(a["realized_pnl"])) - Decimal(str(a["fees"]))
            )
            if not delta.is_finite() or delta != 0:
                findings.append("CASH_CONSERVATION_DIFFERENCE:" + str(delta))
        except KeyError, ArithmeticError:
            findings.append("CASH_CONSERVATION_UNKNOWN")
    for lot in row.get("lots", []):
        try:
            if any(
                not Decimal(str(lot[k])).is_finite() or Decimal(str(lot[k])) <= 0
                for k in ("quantity", "average_price", "stop_price", "multiplier")
            ):
                findings.append("LOT_PROTECTION_OR_PARAMETER_INVALID:" + str(lot["lot_id"]))
        except KeyError, ArithmeticError:
            findings.append("LOT_PARAMETERS_UNKNOWN")
    return findings


SCOPE = """r.created_at>=:since AND r.trigger_payload->>'account_id' IN (:account,:typed)
 AND r.trigger_payload->>'decision_scope'=:scope AND upper(r.trigger_payload->>'instrument') IN ('DCE.LH2701','DCE.I2701')
 AND EXISTS (SELECT 1 FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id
 AND pc.task_key='arch007:producer-claim' AND pc.content->'producer_claim'->>'account_id'=:account
 AND pc.content->'producer_claim'->>'decision_scope'=:scope AND pc.content->'producer_claim'->>'producer_id'=:producer_id
 AND pc.content->'producer_claim'->>'config_version'=:config_version AND pc.content->'producer_claim'->>'generation'=CAST(:generation AS text))"""


def sample(engine, baseline, since):
    from sqlalchemy import text

    p = dict(baseline, typed="simulation_account_" + baseline["account"], since=since)
    with engine.connect() as c:
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))

        def rows(sql, **extra):
            if not sql.lstrip().upper().startswith("SELECT"):
                raise ValueError("SELECT_ONLY")
            return [dict(r) for r in c.execute(text(sql), dict(p, **extra)).mappings()]

        row = rows(
            "SELECT transaction_timestamp() observed_at,current_setting('transaction_read_only') read_only,current_setting('transaction_isolation') isolation,current_database() database"
        )[0]
        if (row["read_only"], row["isolation"], row["database"]) != ("on", "repeatable read", baseline["database"]):
            raise ValueError("READ_ONLY_ISOLATION_OR_DATABASE_MISMATCH")
        row["producer"] = rows(
            "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id::text=:account AND decision_scope=:scope"
        )
        row["mode"] = rows(
            "SELECT version,run_versions_sha256,expires_at FROM fao.autonomy_mode_binding WHERE binding_id::text=:binding_id ORDER BY version DESC LIMIT 1"
        )
        row["control"] = rows(
            "SELECT paused,stop_token IS NOT NULL fenced FROM fao.grok_operator_control WHERE singleton"
        )
        row["service"] = rows(
            "SELECT status,started_at,heartbeat_at,last_quote_at FROM fao.grok_simulation_service WHERE singleton"
        )
        row["latest_scope_workflows_diagnostic_only"] = rows(
            "SELECT * FROM (SELECT r.run_id,r.trigger_origin,r.run_status,r.created_at,r.updated_at,r.trigger_payload->>'instrument' instrument,(SELECT pc.content->'producer_claim' FROM agent_shadow.expert_trace pc WHERE pc.run_id=r.run_id AND pc.task_key='arch007:producer-claim' LIMIT 1) claim,(SELECT a.content->>'failure_code' FROM agent_shadow.artifact a WHERE a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN' LIMIT 1) failure_code,row_number() OVER(PARTITION BY upper(r.trigger_payload->>'instrument') ORDER BY r.created_at DESC,r.run_id DESC) recency FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE r.created_at>=:since AND r.trigger_payload->>'account_id' IN (:account,:typed) AND r.trigger_payload->>'decision_scope'=:scope AND upper(r.trigger_payload->>'instrument') IN ('DCE.LH2701','DCE.I2701')) scoped WHERE recency=1"
        )
        row["scope_workflow_diagnostic_interpretation"] = "UNCLAIMED_OR_OTHER_CLAIM_NEVER_COUNTS_TOWARD_MATURITY"
        row["persisted_sources_not_live_ram"] = rows(
            "SELECT * FROM (SELECT instrument,snapshot_id,event_time,available_time,processed_at,source_ref,status,row_number() OVER(PARTITION BY upper(instrument) ORDER BY processed_at DESC,snapshot_id DESC) recency FROM fao.grok_simulation_market_event WHERE upper(instrument) IN ('DCE.LH2701','DCE.I2701') AND status='CONSUMED') sources WHERE recency=1"
        )
        row["economics"] = rows(
            "SELECT initial_cash,cash,realized_pnl,fees,daily_trading_date FROM fao.grok_simulation_account WHERE account_id::text=:account"
        )
        row["lots"] = rows(
            "SELECT lot_id,instrument,quantity,average_price,stop_price,multiplier,source_fill_id FROM fao.grok_simulation_lot WHERE account_id::text=:account"
        )
        row["orders"] = rows(
            "SELECT order_id,instrument,status,quantity,filled_quantity,stop_price,producer_claim,source_ref,accepted_at FROM fao.grok_simulation_order WHERE account_id::text=:account AND upper(instrument) IN ('DCE.LH2701','DCE.I2701') ORDER BY accepted_at"
        )
        row["fills"] = rows(
            "SELECT f.fill_id,f.order_id,f.instrument,f.quantity,f.price,f.fee,f.filled_at,f.source_ref,o.producer_claim FROM fao.grok_simulation_fill f JOIN fao.grok_simulation_order o USING(order_id) WHERE o.account_id::text=:account AND upper(f.instrument) IN ('DCE.LH2701','DCE.I2701') ORDER BY f.filled_at"
        )
        runs = rows(
            "SELECT r.run_id,r.trigger_origin,r.trigger_payload,r.run_status,r.created_at,r.updated_at FROM agent_checkpoint.v3_autonomy_workflow_run r WHERE "
            + SCOPE
            + " ORDER BY r.created_at LIMIT 2001"
        )
        if len(runs) > 2000:
            raise ValueError("RUN_BOUND_REACHED_NEEDS_NEW_EXPLICIT_SESSION")
        for run in runs:
            run["traces"] = rows(
                "SELECT task_key,recorded_at,request_sha256,content_sha256,content FROM agent_shadow.expert_trace WHERE run_id=:run ORDER BY recorded_at,task_key",
                run=run["run_id"],
            )
            run["claim"] = next(
                t["content"]["producer_claim"] for t in run["traces"] if t["task_key"] == "arch007:producer-claim"
            )
            run["artifacts"] = rows(
                "SELECT kind,recorded_at,content_sha256,content FROM agent_shadow.artifact WHERE run_id=:run AND kind IN ('SNAPSHOT','OPPORTUNITY_SCAN') ORDER BY recorded_at,kind",
                run=run["run_id"],
            )
        row["runs"] = runs
        c.rollback()
    prod = row["producer"]
    mode = row["mode"]
    if len(prod) != 1 or any(
        str(prod[0][k]) != str(baseline[k]) for k in ("producer_id", "generation", "config_version")
    ):
        raise ValueError("EXACT_PRODUCER_BASELINE_MISMATCH")
    if (
        len(mode) != 1
        or mode[0]["version"] != baseline["binding_version"]
        or mode[0]["run_versions_sha256"] != baseline["bundle"]
    ):
        raise ValueError("EXACT_MODE_BUNDLE_BASELINE_MISMATCH")
    row["economic_findings"] = economic_findings(row)
    return row


def persist(row, baseline, output):
    output.mkdir(parents=True, exist_ok=True)
    summaries = []
    for run in row.pop("runs", []):
        summary = inspect_run(run, baseline)
        if not summary["eligible"]:
            continue
        # Every changed natural run gets an immutable full record, including
        # in-progress revisions; mature output cannot be frozen prematurely.
        content = encode(run) + "\n"
        digest = hashlib.sha256(content.encode()).hexdigest()
        dest = output / "runs" / str(run["run_id"]) / (digest + ".json")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            with dest.open("x") as f:
                f.write(content)
        summary["frozen_record"] = str(dest)
        summaries.append(summary)
    row["analyses"] = summaries
    row["latest_mature_llm_analysis"] = {
        i: next((s for s in reversed(summaries) if s["instrument"] == i and s["maturity_candidate"]), None)
        for i in baseline["instruments"]
    }
    row["latest_actual_llm"] = {
        i: next((s for s in reversed(summaries) if s["instrument"] == i and s["real_llm_count"] > 0), None)
        for i in baseline["instruments"]
    }
    row["latest_exact_claimed_workflow"] = {
        i: next((s for s in reversed(summaries) if s["instrument"] == i), None) for i in baseline["instruments"]
    }
    row["trade_counts"] = dict(
        orders=len(row.get("orders", [])), fills=len(row.get("fills", [])), lots=len(row.get("lots", []))
    )
    row["short_circuit_no_llm_count"] = sum(s["real_llm_count"] == 0 for s in summaries)
    row["overall_arch008"] = "IN_PROGRESS/PENDING"
    with (output / "audit.jsonl").open("a") as f:
        f.write(encode(row) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--baseline", type=Path, default=BASE / "plan.json")
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--since", required=True)
    parser.add_argument("--until", default="2026-11-13T03:40:00+00:00")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--database-env-file", type=Path)
    args = parser.parse_args()
    baseline = json.loads(args.baseline.read_text())["baseline"]
    since, until = stamp(args.since), stamp(args.until)
    if since >= until or until > stamp("2026-11-13T03:40:00+00:00"):
        raise ValueError("EXPLICIT_BOUNDED_SESSION_REQUIRED")
    url = os.environ.get("FAO_DATABASE_URL")
    if args.database_env_file:
        values = [
            x.split("=", 1)[1].strip().strip("\"'")
            for x in args.database_env_file.read_text().splitlines()
            if x.startswith("FAO_DATABASE_URL=")
        ]
        if len(values) != 1:
            raise ValueError("ONE_DATABASE_URL_REQUIRED")
        url = values[0]
    if not url:
        raise ValueError("PRIVATE_DATABASE_URL_REQUIRED")
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    if make_url(url).database != baseline["database"]:
        raise ValueError("EXACT_DATABASE_REQUIRED")
    args.output.mkdir(parents=True, exist_ok=True)
    lock = (args.output / "observer.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    session = dict(session_id=args.session_id, since=since.isoformat(), until=until.isoformat(), baseline=baseline)
    session_file = args.output / "session.json"
    if session_file.exists() and json.loads(session_file.read_text()) != session:
        raise ValueError("SESSION_BASELINE_CHANGED_USE_NEW_OUTPUT_AND_ID")
    if not session_file.exists():
        session_file.write_text(encode(session) + "\n")
    engine = create_engine(url, connect_args={"options": OPTIONS}, pool_pre_ping=True)
    previous, seen_mature, seen_failures, errors = None, set(), set(), 0
    try:
        while datetime.now(UTC) < until:
            if sum(f.stat().st_size for f in args.output.rglob("*") if f.is_file()) >= MAX_BYTES:
                print(encode({"state": "EVIDENCE_BYTE_BOUND_STOP"}), flush=True)
                break
            try:
                row = persist(sample(engine, baseline, since), baseline, args.output)
                errors = 0
                state = {k: row[k] for k in ("producer", "mode", "control", "economic_findings")}
                if state != previous:
                    print(encode({"event": "STATE_CHANGE", **state}), flush=True)
                    previous = state
                for analysis in row["analyses"]:
                    ident = analysis["run_id"]
                    if analysis["maturity_candidate"] and ident not in seen_mature:
                        print(encode({"event": "NEW_MATURE_RUN", **analysis}), flush=True)
                        seen_mature.add(ident)
                    for failure in analysis["failures"]:
                        key = (ident, failure["role"], failure["failure_code"])
                        if failure["category"] == "PROVIDER_FAILURE" and key not in seen_failures:
                            print(encode({"event": "NEW_PROVIDER_FAILURE", "run_id": ident, **failure}), flush=True)
                            seen_failures.add(key)
            except Exception as exc:
                errors += 1
                # Error messages can contain URLs; record only safe exception type.
                record = {
                    "event": "OBSERVATION_ERROR",
                    "at": datetime.now(UTC),
                    "error_type": type(exc).__name__,
                    "error_code": str(exc)
                    if str(exc).replace("_", "").isupper() and str(exc).replace("_", "").isalpha()
                    else "DETAIL_WITHHELD",
                    "consecutive_errors": errors,
                }
                with (args.output / "audit.jsonl").open("a") as f:
                    f.write(encode(record) + "\n")
                print(encode(record), flush=True)
                if errors >= 5 or not args.watch:
                    raise SystemExit(2)
            if not args.watch:
                break
            time.sleep(min(60, max(0, (until - datetime.now(UTC)).total_seconds())))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
