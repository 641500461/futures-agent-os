"""Replay existing 58-run strategy data gates and model receipt validation without provider calls."""

import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import hashlib
import json

from futures_agent_os.adapters.codex_app_server import LocalProviderDeadlineExceeded
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke, prompt, schema
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry, _quote_facts


def timing(value):
    return datetime.fromisoformat(value)


def gate_failure(snapshot, requirement, assessment):
    gaps = assessment["gaps"]
    if not gaps:
        return None
    if gaps != ["NEED_MORE_DATA:quotes"]:
        return ",".join(gaps)
    samples = snapshot["research_quote_window"]["records"]
    if len(samples) < requirement.min_samples:
        return "too_few_samples"
    facts = _quote_facts(snapshot, requirement)
    if facts is None:
        return "ineligible_sample_metadata"
    minutes = [timing(t) for t in facts["sample_times"]]
    newest = timing(facts["latest_at"])
    cutoff = timing(snapshot["snapshot_at"])
    problems = []
    if any(b - a != timedelta(seconds=requirement.duration_seconds) for a, b in zip(minutes, minutes[1:])):
        problems.append("nonconsecutive_sample_minutes")
    if not timedelta() <= cutoff - newest <= timedelta(seconds=requirement.max_age_seconds):
        problems.append("latest_sample_stale")
    if not minutes[-1] <= newest < minutes[-1] + timedelta(seconds=requirement.duration_seconds):
        problems.append("latest_event_outside_sample_minute")
    assert problems, "An original verifier predicate needs to be accounted for"
    return "+".join(problems)


def gate_replay(run, registry):
    snapshot = run["snapshot"]
    result = run["result"]
    if snapshot is None:
        return {"strict": "NO_SNAPSHOT", "recorded_assessment": False}
    contract = next(c for c in registry.contracts if c.instrument == run["instrument"])
    (requirement,) = contract.requirements
    gate = registry.assess(contract.binding, snapshot)
    matching_record = result.get("strategy_data_assessment")
    if not matching_record:
        matching_record = next(
            (a for a in result.get("strategy_data_assessments", []) if a["binding"] == contract.binding), None
        )
    if matching_record:
        assert gate == matching_record
    one_sample = replace(contract, requirements=(replace(requirement, min_samples=1),))
    age_only = replace(contract, requirements=(replace(requirement, max_age_seconds=2 * requirement.max_age_seconds),))
    variants = {
        name: StrategyDataRegistry((new,)).assess(new.binding, snapshot)["status"]
        for name, new in [("one_sample_only", one_sample), ("age_limit_180_only", age_only)]
    }
    window = snapshot.get("research_quote_window", {})
    samples = window.get("records", [])
    now = timing(snapshot["snapshot_at"])
    # Keep the original cutoff, freshness and evidence. Search only older
    # prefixes for the most recent pair that actually existed at the cutoff.
    last_valid_pair = None
    if gate["status"] == "BLOCKED":
        for end in range(len(samples) - 1, requirement.min_samples - 1, -1):
            prefix = {**snapshot, "research_quote_window": {**window, "records": samples[:end]}}
            if registry.assess(contract.binding, prefix)["status"] == "DATA_SUFFICIENT":
                last_valid_pair = [r["sample_minute"] for r in samples[end - requirement.min_samples : end]]
                break
    return {
        "strict": gate["status"],
        "recorded_assessment": bool(matching_record),
        "gaps": gate["gaps"],
        "failure": gate_failure(snapshot, requirement, gate),
        "contract_sha256": gate["contract_sha256"],
        "variants": variants,
        "older_still_fresh_pair": last_valid_pair,
        "sample_count": len(samples),
        "last_sample_minutes": [r["sample_minute"] for r in samples[-requirement.min_samples :]],
        "last_quote_clock": {key: samples[-1][key] for key in ("event_time", "as_of", "sample_minute")}
        if samples
        else None,
        "latest_age_seconds": (now - timing(samples[-1]["event_time"])).total_seconds() if samples else None,
    }


def receipt_replay(row):
    trace = row["content"]
    profile_hash = trace["profile_sha256"]
    assert digest(trace["profile"]) == profile_hash and digest(trace["input"]) == trace["input_sha256"]
    assert digest(trace) == row["content_sha256"]
    profile = ExpertProfile(**trace["profile"]["config"])
    assert digest(prompt(profile.role, profile.revision)) == trace["profile"]["prompt_sha256"]
    assert digest(schema(profile.role)) == trace["profile"]["schema_sha256"]
    receipt = trace.get("provider_receipt")
    timer = trace.get("timeout_provenance")
    assert receipt is not None or timer is not None

    def frozen_transport(request):
        assert request["model"] == profile.model and request["effort"] == profile.effort
        if receipt is not None:
            return receipt
        raise LocalProviderDeadlineExceeded(timer["wait_stage"], timer["original_error_type"])

    replayed = invoke(
        profile,
        trace["input"],
        frozen_transport,
        profile_payload=trace["profile"],
        timeout_seconds=trace["budget"]["wall_seconds"],
    )
    for key in ("status", "failure_code", "output", "timeout_provenance", "token_usage_validation"):
        assert replayed.get(key) == trace.get(key), (row["task_key"], key)
    stored_receipt = receipt or {}
    return {
        "role": row["task_key"],
        "profile_sha256": profile_hash,
        "provider_model": stored_receipt.get("model"),
        "effort": stored_receipt.get("reasoning_effort"),
        "status": replayed["status"],
        "failure_code": replayed.get("failure_code"),
        "timeout": timer,
        "wall_budget_seconds": trace["budget"]["wall_seconds"],
        "provider_failure": stored_receipt.get("provider_failure"),
        "provider_status": stored_receipt.get("status"),
        "decision": (replayed.get("output") or {}).get("decision"),
        "usage_total": (stored_receipt.get("usage") or {}).get("totalTokens"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    source_bytes = args.input.read_bytes()
    artifact = json.loads(source_bytes)
    registry = StrategyDataRegistry.from_policy(artifact["execution_policy"])
    rows = []
    for run in artifact["runs"]:
        result = run["result"]
        assert digest(result) == run["result_sha256"]
        if run["snapshot"] is not None:
            assert digest(run["snapshot"]) == run["snapshot_sha256"]
        gate = gate_replay(run, registry)
        calls = [receipt_replay(t) for t in run["traces"] if t["content"].get("implementation_kind") == "LLM_PROVIDER"]
        failed = any(c["status"] != "COMPLETED" for c in calls)
        outcome = result.get("decision")
        reason = (result.get("research_result") or {}).get("summary")
        if failed:
            stage = "model_failure"
        elif result.get("failure_code"):
            stage = (
                "runtime_error_without_receipt"
                if result["failure_code"] == "RuntimeError" and not calls
                else "early_failure"
            )
        elif gate["strict"] == "BLOCKED":
            stage = "data_gate"
        elif gate["strict"] == "DATA_SUFFICIENT" and outcome in {"NO_TRADE", "DEFER"}:
            stage = "data_pass_" + outcome.lower()
        else:
            stage = "unclassified"
        assert result.get("candidate_ready") is False and run["owner_outcome"] is None and run["order_id"] is None
        rows.append(
            {
                "run_id": run["run_id"],
                "instrument": run["instrument"],
                "created_at": run["created_at"],
                "updated_at": run["updated_at"],
                "stage": stage,
                "output": outcome,
                "candidate_ready": False,
                "assessment": gate,
                "calls": calls,
                "recorded_failure_code": result.get("failure_code"),
                "model_decision_context": (reason or "")
                .split("The three")[0]
                .split("Three closed")[0]
                .split("The separate frozen")[0][:1200],
            }
        )
    blocked = [r for r in rows if r["assessment"]["strict"] == "BLOCKED"]
    summary = {
        "start": artifact["start"],
        "cutoff": artifact["cutoff"],
        "frozen_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "new_orders": artifact["account_result"]["new_orders"],
        "runs_by_stage": dict(Counter(r["stage"] for r in rows)),
        "strict_assessment_all_inputs": dict(Counter(r["assessment"]["strict"] for r in rows)),
        "matched_recorded_assessments": sum(r["assessment"]["recorded_assessment"] for r in rows),
        "all_input_gate_failures": dict(Counter(r["assessment"]["failure"] for r in blocked)),
        "one_sample_recovered_inputs": sum(
            r["assessment"]["variants"]["one_sample_only"] == "DATA_SUFFICIENT" for r in blocked
        ),
        "age_180_recovered_inputs": sum(
            r["assessment"]["variants"]["age_limit_180_only"] == "DATA_SUFFICIENT" for r in blocked
        ),
        "older_still_fresh_pair_inputs": sum(bool(r["assessment"]["older_still_fresh_pair"]) for r in blocked),
        "model_receipts": dict(
            Counter(
                f"{c['role']}:{c['decision'] if c['status'] == 'COMPLETED' else c['failure_code']}"
                for r in rows
                for c in r["calls"]
            )
        ),
        "model_calls_executed_in_this_replay": 0,
    }
    args.output.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
