"""Unchanged structural-range-reversal/1 temporal holdout setup generation only.

Collect: .venv/bin/python <this file> --collect
Replay:  .venv/bin/python <this file> --input .runtime/structural-holdout-20261207/input.json
No provider, future quote, trigger witness, simulated fill or return calculation.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import importlib.util
import json
from pathlib import Path

from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_shadow import digest

ROOT = Path(__file__).resolve().parents[4]
HERE = Path(__file__).resolve().parent
ORIGINAL = ROOT / "evidence/arch-008/2026-12-01/candidate-proposal-fix"
PRIVATE = ROOT / ".runtime/structural-holdout-20261207/input.json"
START = "2026-12-02T00:00:00+08:00"
END = "2026-12-08T00:00:00+08:00"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def original_module():
    seal = json.loads((ORIGINAL / "shortlist-verification.json").read_text())
    for name, expected in seal["sha256"].items():
        assert sha(ORIGINAL / name) == expected, f"ORIGINAL_CHANGED:{name}"
    spec = importlib.util.spec_from_file_location("frozen_shortlist", ORIGINAL / "shortlist.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.VERSION == "structural-range-reversal/1"
    assert sha(module.INPUT) == seal["input_sha256"], "ORIGINAL_INPUT_CHANGED"
    original_cutoff = json.loads(module.INPUT.read_text())["cutoff"]
    assert datetime.fromisoformat(original_cutoff) < datetime.fromisoformat(START)
    return module


def collect():
    config = json.loads((ROOT / ".runtime/maint004/installed.json").read_text())
    manifest = json.loads((ROOT / ".runtime/main-combined-release-20261204/main/manifest.ready.json").read_text())
    assert config["real_routing_enabled"] is False
    assert config["decision_scope"] == "main-lh-i-simulation"
    params = dict(
        account=config["account_id"].removeprefix("simulation_account_"),
        typed=config["account_id"],
        scope=config["decision_scope"],
        config=config["config_version"],
        generation="25",
        start=START,
        end=END,
    )
    engine = create_engine(
        manifest["db_url"],
        hide_parameters=True,
        connect_args={"options": "-c default_transaction_read_only=on -c statement_timeout=30000"},
    )
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            cutoff = c.execute(text("SELECT transaction_timestamp()")).scalar_one()
            params["cutoff"] = cutoff
            active = dict(
                c.execute(
                    text("""SELECT generation,config_version,state
                FROM fao.arch_producer_binding WHERE account_id::text=:account
                AND decision_scope=:scope AND producer_id='internal-main' """),
                    params,
                )
                .mappings()
                .one()
            )
            assert active["generation"] == 25 and active["config_version"] == config["config_version"]
            rows = [
                dict(v)
                for v in c.execute(
                    text("""
SELECT r.run_id::text,r.created_at,r.updated_at,r.run_status,r.trigger_origin,
 r.trigger_payload->>'scheduled_for' AS scheduled_for,
 r.trigger_payload->>'instrument' AS instrument,
 s.content AS snapshot,a.content AS result,
 pin.content->'producer_claim' AS producer_claim
FROM agent_checkpoint.v3_autonomy_workflow_run r
JOIN agent_shadow.expert_trace pin ON pin.run_id=r.run_id AND pin.task_key='arch007:producer-claim'
LEFT JOIN agent_shadow.artifact s ON s.run_id=r.run_id AND s.kind='SNAPSHOT'
LEFT JOIN agent_shadow.artifact a ON a.run_id=r.run_id AND a.kind='OPPORTUNITY_SCAN'
WHERE r.created_at>=CAST(:start AS timestamptz) AND r.created_at<CAST(:end AS timestamptz)
 AND r.created_at<=:cutoff AND r.trigger_origin IN ('SCHEDULE','MARKET')
 AND r.trigger_idempotency_key LIKE 'arch002:%'
 AND r.trigger_payload->>'account_id' IN (:account,:typed)
 AND r.trigger_payload->>'decision_scope'=:scope
 AND r.trigger_payload->>'instrument'='DCE.LH2701'
 AND pin.content->'producer_claim'->>'producer_id'='internal-main'
 AND pin.content->'producer_claim'->>'account_id'=:account
 AND pin.content->'producer_claim'->>'decision_scope'=:scope
 AND pin.content->'producer_claim'->>'config_version'=:config
 AND pin.content->'producer_claim'->>'generation'=:generation
ORDER BY r.created_at,r.run_id
"""),
                    params,
                ).mappings()
            ]
    finally:
        engine.dispose()
    assert len(rows) == len({r["run_id"] for r in rows}), "DUPLICATE_ARTIFACT_OR_RUN"
    for row in rows:
        result = row["result"]
        row["snapshot_sha256"] = digest(row["snapshot"]) if row["snapshot"] else None
        row["result_sha256"] = digest(result) if result else None
        row["result"] = (
            {k: result.get(k) for k in ("candidate_ready", "strategy_data_assessment", "decision", "failure_code")}
            if result
            else None
        )
    frozen = dict(
        schema="arch008.structural-holdout-input/1",
        observed_at=cutoff.isoformat(),
        start=START,
        end_exclusive=END,
        instrument="DCE.LH2701",
        generation=25,
        config_version=config["config_version"],
        decision_scope=config["decision_scope"],
        account_id=config["account_id"],
        producer_id="internal-main",
        read_only=True,
        selection="All exact pinned SCHEDULE/MARKET runs by created_at; no result/status/eligibility filtering.",
        original_rule_sha256=sha(ORIGINAL / "shortlist.py"),
        runs=rows,
    )
    PRIVATE.parent.mkdir(parents=True, exist_ok=True)
    assert not PRIVATE.exists(), "INPUT_ALREADY_FROZEN_USE_REPLAY"
    PRIVATE.write_text(json.dumps(frozen, ensure_ascii=False, indent=2, default=str) + "\n")
    return PRIVATE


def audit(frozen):
    module = original_module()
    assert frozen["instrument"] == "DCE.LH2701" and frozen["generation"] == 25
    assert frozen["decision_scope"] == "main-lh-i-simulation" and frozen["read_only"] is True
    assert frozen["original_rule_sha256"] == sha(ORIGINAL / "shortlist.py")
    start, end, observed = map(
        datetime.fromisoformat, (frozen["start"], frozen["end_exclusive"], frozen["observed_at"])
    )
    assert start == datetime.fromisoformat(START) and end == datetime.fromisoformat(END)
    seen, rows = set(), []
    for run in frozen["runs"]:
        assert run["run_id"] not in seen
        seen.add(run["run_id"])
        assert run["instrument"] == "DCE.LH2701" and run["trigger_origin"] in ("SCHEDULE", "MARKET")
        assert start <= datetime.fromisoformat(run["created_at"]) < end
        assert datetime.fromisoformat(run["created_at"]) <= observed
        claim = run["producer_claim"]
        assert str(claim["generation"]) == "25" and claim["config_version"] == frozen["config_version"]
        assert claim["decision_scope"] == frozen["decision_scope"] and claim["producer_id"] == "internal-main"
        assert claim["account_id"] == frozen["account_id"].removeprefix("simulation_account_")
        row = dict(
            run_id=run["run_id"],
            created_at=run["created_at"],
            scheduled_for=run["scheduled_for"],
            trigger_origin=run["trigger_origin"],
            run_status=run["run_status"],
            data_status=((run.get("result") or {}).get("strategy_data_assessment") or {}).get("status"),
        )
        snapshot = run["snapshot"]
        if not isinstance((run.get("result") or {}).get("strategy_data_assessment"), dict):
            generated = dict(setups=[], skipped="NO_ORIGINAL_DATA_ASSESSMENT")
        elif snapshot is None:
            generated = dict(setups=[], skipped="NO_ARCHIVED_SNAPSHOT")
        else:
            assert digest(snapshot) == run["snapshot_sha256"]
            assert snapshot["instrument"] == "DCE.LH2701" and snapshot["decision_scope"] == frozen["decision_scope"]
            assert datetime.fromisoformat(snapshot["snapshot_at"]) <= observed
            # Missing original shape is retained as unavailable, never patched with later data.
            try:
                generated = module.generate(run)
            except (KeyError, TypeError, AssertionError, ValueError, ArithmeticError) as e:
                generated = dict(setups=[], skipped="ARCHIVED_INPUT_UNUSABLE", error_type=type(e).__name__)
        row.update(generated)
        rows.append(row)
    setups = [s for r in rows for s in r["setups"]]
    watches = [s for s in setups if s["status"] == "CONDITIONAL_WATCH"]
    return dict(
        schema="arch008.structural-holdout-generation/1",
        rule=module.VERSION,
        start=START,
        end_exclusive=END,
        observed_at=frozen["observed_at"],
        generation=25,
        config_version=frozen["config_version"],
        instrument="DCE.LH2701",
        summary=dict(
            runs=len(rows),
            data_status_counts=Counter(r["data_status"] or "NO_ASSESSMENT" for r in rows),
            run_status_counts=Counter(r["run_status"] for r in rows),
            skipped=Counter(r["skipped"] for r in rows if r.get("skipped")),
            runs_with_setups=sum(bool(r["setups"]) for r in rows),
            setup_status_counts=Counter(s["status"] for s in setups),
            watch_directions=Counter(s["direction"] for s in watches),
            runs_with_watch=sum(any(s["status"] == "CONDITIONAL_WATCH" for s in r["setups"]) for r in rows),
            blocker_counts=Counter(b for s in setups for b in s["blockers"]),
            by_created_date=Counter(str(r["created_at"])[:10] for r in rows),
        ),
        rows=rows,
        candidate_ready=False,
        execution_authority=False,
        semantics="Temporal holdout generation audit only. Conditional watches are hypotheses, not approved candidates. "
        "No later quotes, trigger verification, fill/stop path, win rate, expected value or return claim. "
        "All frozen thresholds unchanged; not prospective online execution or strategy qualification.",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", action="store_true")
    parser.add_argument("--input", type=Path, default=PRIVATE)
    parser.add_argument("--output", type=Path, default=HERE / "generation-audit.json")
    args = parser.parse_args()
    original_module()  # Check original seals before any collection.
    path = collect() if args.collect else args.input
    frozen = json.loads(path.read_text())
    result = audit(frozen)
    result["input_sha256"] = sha(path)
    result["rule_sha256"] = sha(ORIGINAL / "shortlist.py")
    result["audit_script_sha256"] = sha(Path(__file__))
    result["assigned_model"] = "gpt-6.1-sol"
    result["assigned_reasoning_effort"] = "medium"
    result["actual_model"] = result["actual_reasoning_effort"] = "NOT_EXPOSED"
    result["provider_calls"] = result["production_writes"] = 0
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
