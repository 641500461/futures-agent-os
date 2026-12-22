"""Bounded Nov6-night v5 segment SELECT-only partial A04–A08 observer. Default stages only.

Reuses the historic sampler's SELECT allowlist/redaction without modifying its
files. No source/model/owner/worker command, service activation, or full-day claim.
"""

from __future__ import annotations
import argparse
from datetime import datetime, UTC
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from sqlalchemy import create_engine, text

REPO = Path(__file__).resolve().parents[4]
PRIVATE = REPO / ".runtime/arch008-private/2026-11-06/night-observer-v5"
STOP = datetime.fromisoformat("2026-11-07T02:40:00+08:00")
CLOSE = datetime.fromisoformat("2026-11-07T02:30:00+08:00")
MAX_ROWS, MAX_ERRORS, MAX_BYTES = 400, 5, 64 * 1024 * 1024
MAX_PRESERVED_BYTES = 128 * 1024 * 1024
spec = importlib.util.spec_from_file_location(
    "arch008_historical_sampler", REPO / "evidence/arch-008/2026-11-03/collector.py"
)
historic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(historic)
JOBS = (
    "com.qiu.futures-agent-os.simulation",
    "sg.fao.arch007.learning",
    "sg.fao.arch007.delivery",
    "sg.fao.arch008.research-refresh",
)
PIN = "join agent_shadow.expert_trace p on p.run_id=w.run_id and p.task_key='arch007:producer-claim' where p.content->'producer_claim'->>'generation'=:generation and p.content->'producer_claim'->>'config_version'=:config and w.trigger_payload->>'account_id'=:account_id and w.trigger_payload->>'instrument'=:instrument and w.trigger_payload->>'decision_scope'=:scope and w.created_at>=:since"
QUERIES = {k: v for k, v in historic.QUERIES.items() if k not in {"runs", "traces", "context"}}
QUERIES["quote"] = (
    "select m.snapshot_id,m.instrument,m.as_of,e.source_ref,e.snapshot_sha256,e.observation_sha256,e.event_time,e.available_time,e.processed_at from fao.grok_simulation_market_mark m join fao.grok_simulation_market_event e using(snapshot_id) where m.instrument=:instrument and e.status='CONSUMED' order by m.consume_seq desc limit 1"
)
QUERIES.update(
    {
        "runs": "select w.run_id,w.trigger_origin,w.run_status,w.current_stage,w.created_at,w.updated_at,p.content->'producer_claim' producer_claim from agent_checkpoint.v3_autonomy_workflow_run w "
        + PIN
        + " order by w.created_at desc limit 12",
        "traces": "select t.run_id,t.task_key,t.request_sha256,t.content_sha256,t.recorded_at,t.content->>'status' status,t.content->>'failure_code' failure_code from agent_shadow.expert_trace t join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) "
        + PIN
        + " order by t.recorded_at desc limit 64",
        "artifacts": "select a.run_id,a.kind,a.content_sha256,a.recorded_at,a.content->'producer_claim' producer_claim,a.content->'research_binding' research_binding,a.content->'research_result'->'research_binding' selected_binding,a.content->'learning_inputs' learning_inputs,a.content->'research_bar_coverage' bar_coverage,a.content->'research_bar_source_refs' bar_refs,jsonb_path_query_array(a.content,'$.research_proposals[*].research_binding') proposal_bindings from agent_shadow.artifact a join agent_checkpoint.v3_autonomy_workflow_run w using(run_id) "
        + PIN
        + " order by a.recorded_at desc limit 24",
        "owner": "select i.request_key,i.outcome,i.reason,i.order_id,i.recorded_at,p.content->'producer_claim' producer_claim,a.content->'research_result'->'research_binding' research_binding from fao.arch_trade_intent i join agent_checkpoint.v3_autonomy_workflow_run w on i.request_key='arch007:'||CAST(w.run_id AS text) left join agent_shadow.artifact a on a.run_id=w.run_id and a.kind='OPPORTUNITY_SCAN' "
        + PIN
        + " and i.requested->'plan'->>'account_id'=:account_id and i.recorded_at>=:since order by i.recorded_at desc limit 24",
        "fills": "select f.fill_id,f.order_id,f.snapshot_id,f.filled_at from fao.grok_simulation_fill f join fao.grok_simulation_order o using(order_id) where o.account_id=:account_uuid and f.filled_at>=:since order by f.filled_at desc limit 24",
        "learning": "select episode_key,reviewed_at,source_sha256,source->'source_refs' source_refs from fao.arch_learning_episode where account_id=:account_uuid and reviewed_at>=:since order by reviewed_at desc limit 24",
        "freezes": "select f.episode_key,f.frozen_sha256,f.frozen_at,f.frozen->'binding' binding from fao.arch_learning_freeze f join fao.arch_learning_episode e using(episode_key) where e.account_id=:account_uuid and f.frozen_at>=:since order by f.frozen_at desc limit 24",
        "results": "select r.episode_key,r.result_ref,r.recorded_at,r.assessment,r.payload->>'content_sha256' result_sha256 from fao.arch_learning_result r join fao.arch_learning_episode e using(episode_key) where e.account_id=:account_uuid and r.recorded_at>=:since order by r.recorded_at desc limit 24",
        "proposal_catalog": "select proposal_ref,semantic_sha256,content_sha256,prepared_at,published_at,expires_at from agent_shadow.research_proposal where account_id=:account_id and decision_scope=:scope and instrument=:instrument order by published_at desc limit 24",
        "research_results": "select proposal_ref,experiment_ref,semantic_sha256,verdict,recorded_at,binding,payload->>'content_sha256' payload_sha256 from agent_shadow.research_proposal_experiment where account_id=:account_id and decision_scope=:scope and instrument=:instrument order by recorded_at desc limit 24",
        "refresh_jobs": "select job_key,state,source_attempts,model_reserved_at,input_sha256,created_at,updated_at,checkpoint->'outcome'->>'status' outcome_status from agent_checkpoint.research_refresh_job where scope->>'account_id'=:account_id and scope->>'decision_scope'=:scope order by created_at desc limit 24",
        "source_catalog": "select dataset_id,manifest_sha256,acquired_at,ingested_at,published_at,metadata from fao.research_bar_publication where instrument=:instrument order by published_at desc limit 8",
    }
)


def should_stop(now, count, size, errors):
    return now >= STOP or count >= MAX_ROWS or size >= MAX_BYTES or errors >= MAX_ERRORS


def services():
    result = {}
    for label in JOBS:
        done = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True, timeout=5
        )
        value = {"present": done.returncode == 0, "returncode": done.returncode}
        for key in ("pid", "state"):
            matched = re.search(r"^\s*" + key + r" = ([A-Za-z0-9_-]+)\s*$", done.stdout, re.M)
            if matched:
                value[key] = matched.group(1)
        result[label] = value
    return result


def preserve_q4(source_ref, root, destination):
    ids = re.findall(r"dataset_[0-9a-f-]{36}", str(source_ref))
    if not ids:
        return {"status": "NO_DATASET_ID_IN_SOURCE_REF", "source_ref": source_ref}
    queue, seen, total = ids[:1], set(), 0
    while queue:
        ident = queue.pop()
        if ident in seen:
            continue
        if len(seen) >= 32:
            raise ValueError("Q4_CLOSURE_BOUND")
        seen.add(ident)
        paths = [root / "manifests" / layer / (ident + ".json") for layer in ("normalized_pit", "raw")]
        paths = [p for p in paths if p.exists()]
        if len(paths) != 1:
            raise ValueError("Q4_MANIFEST_MISSING_OR_AMBIGUOUS")
        path = paths[0]
        manifest = json.loads(path.read_text())
        sha = manifest["content_hash"].removeprefix("sha256:")
        obj = root / "objects" / sha
        if hashlib.sha256(obj.read_bytes()).hexdigest() != sha:
            raise ValueError("Q4_CONTENT_MISMATCH")
        total += obj.stat().st_size
        if total > 8 * 1024 * 1024:
            raise ValueError("Q4_CLOSURE_BYTE_BOUND")
        for src in (path, obj):
            target = destination / src.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            if (
                target.exists()
                and hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(src.read_bytes()).digest()
            ):
                raise ValueError("PRESERVED_FILE_INCOMPLETE_OR_DIFFERENT")
            if not target.exists():
                retained_size = sum(p.stat().st_size for p in destination.rglob("*") if p.is_file())
                if retained_size + src.stat().st_size > MAX_PRESERVED_BYTES:
                    raise ValueError("TOTAL_PRESERVATION_BYTE_BOUND")
                shutil.copy2(src, target)
        queue.extend(manifest["upstream_manifest_ids"])
    return {
        "status": "PRESERVED_LOCAL_ONLY",
        "root": str(destination),
        "source_ref": source_ref,
        "manifest_ids": sorted(seen),
        "bytes": total,
    }


def preserve_recorded_quotes():
    """One bounded post-observation archive, reusing Nov4 ancestry-copy logic.

    Resolve exact deterministic snapshot IDs; never substitute a nearby quote.
    This is local-file work only and is run explicitly before seven-day TTL.
    """
    from futures_agent_os.shared_kernel import EntityId

    path = PRIVATE / "samples.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    targets = {str(q["snapshot_id"]): q for row in rows for q in row.get("quote", [])}
    if not targets:
        return {"status": "NO_RECORDED_QUOTES", "full_stream_preserved": False}
    root = REPO / ".runtime/grok-tq-data"
    earliest = min(datetime.fromisoformat(str(q["as_of"])).timestamp() for q in targets.values()) - 60
    latest = max(datetime.fromisoformat(str(q["as_of"])).timestamp() for q in targets.values()) + 60
    found = {}
    began = time.monotonic()
    scanned = 0
    with os.scandir(root / "manifests/normalized_pit") as entries:
        for entry in entries:
            scanned += 1
            if scanned > 1000000 or time.monotonic() - began > 120:
                break
            if not earliest <= entry.stat().st_mtime <= latest:
                continue
            manifest = json.loads(Path(entry.path).read_text())
            if (
                manifest.get("instrument_universe") != ["SHFE.AG2612"]
                or manifest.get("quality", {}).get("level") != "Q4_EXECUTION"
            ):
                continue
            for purpose in ("EXECUTION", "RESEARCH"):
                snapshot_id = str(
                    EntityId.deterministic("market_snapshot", f"tqsdk-q4:{manifest['dataset_id']}:{purpose}").value
                )
                if snapshot_id not in targets:
                    continue
                obj = root / "objects" / manifest["content_hash"].removeprefix("sha256:")
                data = json.loads(obj.read_bytes())
                if datetime.fromisoformat(data["as_of"]["recorded_at"]) != datetime.fromisoformat(
                    str(targets[snapshot_id]["as_of"])
                ):
                    raise ValueError("EXACT_Q4_SNAPSHOT_TIME_MISMATCH")
                found[snapshot_id] = preserve_q4(manifest["dataset_id"], root, PRIVATE / "market-preserved")
            if len(found) == len(targets):
                break
    record = {
        "status": "BOUNDED_SAMPLED_QUOTE_PRESERVATION",
        "at": datetime.now(UTC).isoformat(),
        "target_snapshot_count": len(targets),
        "preserved_count": len(found),
        "unmatched_snapshot_ids": sorted(set(targets) - set(found)),
        "scanned_entries": scanned,
        "scan_seconds": time.monotonic() - began,
        "exact_closures": found,
        "full_stream_preserved": False,
        "license": "LOCAL_ONLY",
        "retention_policy_changed": False,
    }
    (PRIVATE / "quote-preservation.json").write_text(json.dumps(record, indent=2) + "\n")
    return record


def sample(engine, cfg, generation, since):
    params = {
        "account_id": cfg["account_id"],
        "account_uuid": cfg["account_id"].removeprefix("simulation_account_"),
        "scope": cfg["decision_scope"],
        "instrument": cfg["instrument"],
        "config": cfg["config_version"],
        "generation": str(generation),
        "since": since,
    }
    with engine.connect() as c:
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        assert c.execute(text("show transaction_read_only")).scalar_one() == "on"
        assert c.execute(text("show transaction_isolation")).scalar_one() == "repeatable read"
        row = {
            "observed_at": c.execute(text("select transaction_timestamp()")).scalar_one(),
            "isolation": "repeatable read",
            "transaction_read_only": "on",
            "scope": "PARTIAL_NOV6_NIGHT_V5_NOT_FULL_DAY_NOT_ACCEPTANCE",
        }
        for key, sql in QUERIES.items():
            row[key] = [dict(x) for x in c.execute(text(sql), params).mappings()]
        c.rollback()
    if (
        len(row["producer"]) != 1
        or row["producer"][0]["generation"] != generation
        or not row["producer"][0]["config_match"]
    ):
        raise ValueError("ACTUAL_NEW_GENERATION_CONFIG_MISMATCH")
    row["jobs"] = services()
    config_path = REPO / ".runtime/arch008-research-inputs/provider-environment-v4/research-config.json"
    if config_path.exists():
        config = json.loads(config_path.read_text())
        qualification_path = Path(config["qualification_file"])
        row["research_profile"] = {
            "config_path": str(config_path),
            "config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
            "qualification_path": str(qualification_path),
            "qualification_present": qualification_path.exists(),
        }
        if qualification_path.exists():
            qualification = json.loads(qualification_path.read_text())
            row["research_profile"].update(
                qualification_sha256=hashlib.sha256(qualification_path.read_bytes()).hexdigest(),
                scope=qualification.get("scope"),
                status=qualification.get("qualification", {}).get("status"),
                profile_sha256=qualification.get("qualification", {}).get("profile_sha256"),
                qualification_activation=qualification.get("activation"),
            )
    row["q4_preservation"] = [
        preserve_q4(q["source_ref"], REPO / ".runtime/grok-tq-data", PRIVATE / "market-preserved") for q in row["quote"]
    ]
    if config_path.exists() and config.get("activation_file"):
        active_path = Path(config["activation_file"])
        row["runtime_research_activation"] = {"path": str(active_path), "present": active_path.exists()}
        if active_path.exists():
            active = json.loads(active_path.read_text())
            row["runtime_research_activation"].update(
                sha256=hashlib.sha256(active_path.read_bytes()).hexdigest(),
                status=active.get("status"),
                scope=active.get("scope"),
                active_from=active.get("active_from"),
                active_until=active.get("active_until"),
            )
    row["readiness"] = "NOT_CERTIFIED_BY_OBSERVER"
    return row


def encode_sample(row, errors, sample_ok):
    """An oversized row counts as a consecutive observation error."""
    line = historic.redact(row) + "\n"
    if len(line.encode()) > 512 * 1024:
        line = historic.redact({"observed_at": datetime.now(UTC), "classification": "OVERSIZE_SAMPLE_GAP"}) + "\n"
        return line, errors + 1
    return line, 0 if sample_ok else errors


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run", action="store_true")
    p.add_argument("--preserve-recorded-quotes", action="store_true")
    p.add_argument("--once", action="store_true")
    p.add_argument("--generation", type=int, required=True)
    p.add_argument("--config-version", required=True)
    p.add_argument("--since", required=True)
    p.add_argument("--installed-config", type=Path, default=REPO / ".runtime/arch007-installed-runtime.json")
    p.add_argument("--database-env-file", type=Path, required=True)
    args = p.parse_args()
    since = datetime.fromisoformat(args.since)
    if since.tzinfo is None:
        raise ValueError("AWARE_NEW_GENERATION_SINCE_REQUIRED")
    if not args.run:
        print(
            json.dumps(
                {
                    "status": "STAGED_NO_SQL_NO_SERVICE_QUERY_NO_SOURCE_OR_MODEL_CALL",
                    "stop_at": STOP.isoformat(),
                    "generation": args.generation,
                }
            )
        )
        return
    if args.preserve_recorded_quotes:
        result = preserve_recorded_quotes()
        print(
            json.dumps(
                {
                    key: result[key]
                    for key in ("status", "target_snapshot_count", "preserved_count", "full_stream_preserved")
                    if key in result
                }
            )
        )
        return
    cfg = json.loads(args.installed_config.read_text())
    if cfg["config_version"] != args.config_version:
        raise ValueError("EXACT_ACTUAL_INSTALLED_CONFIG_REQUIRED")
    values = [
        line.split("=", 1)[1].strip()
        for line in args.database_env_file.read_text().splitlines()
        if line.startswith("FAO_DATABASE_URL=")
    ]
    if len(values) != 1 or not values[0]:
        raise ValueError("ONE_PLAIN_PRIVATE_DATABASE_URL_REQUIRED")
    url = values[0]
    PRIVATE.mkdir(parents=True, exist_ok=True)
    lock = (PRIVATE / "observer.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    engine = create_engine(url, connect_args={"options": historic.READ_ONLY_OPTIONS})
    path = PRIVATE / "samples.jsonl"
    count = sum(1 for _ in path.open()) if path.exists() else 0
    errors = 0
    try:
        while not should_stop(datetime.now(UTC), count, path.stat().st_size if path.exists() else 0, errors):
            try:
                row = sample(engine, cfg, args.generation, since)
                sample_ok = True
            except Exception as exc:
                sample_ok = False
                errors += 1
                row = {
                    "observed_at": datetime.now(UTC),
                    "classification": "SAMPLING_ERROR",
                    "error_type": type(exc).__name__,
                    "consecutive_errors": errors,
                }
            line, errors = encode_sample(row, errors, sample_ok)
            if (path.stat().st_size if path.exists() else 0) + len(line.encode()) > MAX_BYTES:
                break
            with path.open("a") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())
            count += 1
            (PRIVATE / "status.json").write_text(
                historic.redact(
                    {
                        "state": "ONE_SHOT_COMPLETE" if args.once else "RUNNING",
                        "count": count,
                        "errors": errors,
                        "at": datetime.now(UTC),
                        "stop_at": STOP,
                        "full_day_claim": False,
                        "task_acceptance": "PENDING",
                    }
                )
                + "\n"
            )
            if args.once:
                return
            time.sleep(60)
    finally:
        engine.dispose()
        (PRIVATE / "final-status.json").write_text(
            historic.redact(
                {
                    "state": "STOPPED_BOUND_OR_EXIT",
                    "count": count,
                    "errors": errors,
                    "at": datetime.now(UTC),
                    "full_day_claim": False,
                    "task_acceptance": "PENDING",
                }
            )
            + "\n"
        )


if __name__ == "__main__":
    main()
