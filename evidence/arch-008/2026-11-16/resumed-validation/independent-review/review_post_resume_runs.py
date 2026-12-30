"""Offline independent review of exact post-resume natural runs; never reads DB or calls models."""

import argparse
from collections import Counter
from datetime import datetime, UTC
import hashlib
import json
from pathlib import Path
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry

BASE = Path("/Users/qiu/work/futures-agent-os/evidence/arch-008/2026-11-16/resumed-validation")
RESUMED = datetime.fromisoformat("2026-11-16T05:40:09.829728+00:00")
POLICY = json.loads((BASE / "independent-review/r6-execution-policy.json").read_text())
REGISTRY = StrategyDataRegistry.from_policy(POLICY)
PROFILES = json.loads((BASE / "independent-review/r6-profile-provenance.json").read_text())["profile_sha256"]


def stamp(v):
    return datetime.fromisoformat(str(v)).astimezone(UTC)


def latest(folder):
    items = [(f, json.loads(f.read_text())) for f in folder.glob("*.json")]
    return max(
        items, key=lambda item: (stamp(item[1]["updated_at"]), len(item[1]["traces"]), len(item[1]["artifacts"]))
    )


def review(path, raw):
    outcome = {
        "run_id": raw["run_id"],
        "instrument": raw["trigger_payload"]["instrument"],
        "origin": raw["trigger_origin"],
        "created_at": raw["created_at"],
        "scheduled_for": raw["trigger_payload"].get("scheduled_for"),
        "raw_ref": str(path),
        "raw_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "run_status": raw["run_status"],
        "failures": [],
    }
    if raw["trigger_origin"] not in {"SCHEDULE", "MARKET"} or stamp(raw["created_at"]) < RESUMED:
        return {**outcome, "eligible": False, "reason": "MAINTENANCE_OR_CREATED_BEFORE_EXACT_RESUME"}
    outcome["eligible"] = True
    traces = {t["task_key"]: t["content"] for t in raw["traces"]}
    outcome["failures"] = [
        {
            "role": k,
            "code": t.get("failure_code"),
            "timeout_classification": t.get("timeout_classification"),
            "timeout_provenance": t.get("timeout_provenance"),
            "receipt_observed": bool(t.get("provider_receipt")),
        }
        for k, t in traces.items()
        if t.get("failure_code")
    ]
    arts = {a["kind"]: a["content"] for a in raw["artifacts"]}
    if "OPPORTUNITY_SCAN" not in arts:
        return {**outcome, "passed": False, "reason": "NOT_YET_COMPLETED_SCAN"}
    result = arts["OPPORTUNITY_SCAN"]
    snap = arts["SNAPSHOT"]
    outcome["assessment"] = result.get("strategy_data_assessment")
    outcome["decision"] = result.get("decision")
    outcome["summary"] = result.get("summary")
    outcome["scan_failure"] = result.get("failure_code")
    outcome["synthesis_dispatch"] = result.get("synthesis_dispatch")
    assert raw["claim"] == {
        "account_id": "00000000-0000-7636-a58b-971d39e5c4f2",
        "decision_scope": "main-lh-i-simulation",
        "producer_id": "internal-main",
        "generation": 5,
        "config_version": "effe70c64e69c5419722cd201cebd10d5b563dce36d956e64efa6ff0c24ec666",
    }
    if not isinstance(outcome["assessment"], dict):
        return {**outcome, "passed": False, "reason": "EXACT_ASSESSMENT_UNAVAILABLE_KEEP_REAL_FAILURES"}
    assert result["strategy_data_policy_sha256"] == digest(POLICY)
    recomputed = REGISTRY.assess(outcome["assessment"]["binding"], snap)
    assert recomputed == outcome["assessment"]
    outcome["assessment_recomputed_exact"] = True
    if recomputed["status"] != "DATA_SUFFICIENT" or recomputed["gaps"]:
        return {**outcome, "passed": False, "reason": "ACTUAL_CURRENT_DATA_WINDOW_GAP"}
    if not all(traces.get(k, {}).get("status") == "COMPLETED" for k in ["main_select", "strategy", "main_synthesize"]):
        return {**outcome, "passed": False, "reason": "THREE_REAL_ANALYSIS_TURNS_NOT_COMPLETED"}
    records = []
    for role in ["main_select", "strategy", "main_synthesize"]:
        t = traces[role]
        receipt = t["provider_receipt"]
        assert t["implementation_kind"] == "LLM_PROVIDER" and not t.get("failure_code")
        assert t["profile_sha256"] == PROFILES[role] == digest(t["profile"])
        assert t["input_sha256"] == digest(t["input"]) and t["input"]["snapshot"] == snap
        assert (
            receipt["status"] == "completed"
            and receipt["timed_out"] is False
            and receipt["provider_response_observed"] is True
        )
        assert (
            receipt["model"] == "gpt-6.1-sol"
            and receipt["reasoning_effort"] == "low"
            and receipt["model_provider"] == "openai"
        )
        assert receipt["usage"]["totalTokens"] > 0
        reviews = t["input"]["snapshot"]["trade_review_inputs"]
        assert len(reviews) == 3
        assert all(x["facts"]["later_research"]["result"]["verdict"] == "NEED_MORE_DATA" for x in reviews)
        assert all(
            x["instrument"] == outcome["instrument"]
            and x["decision_scope"] == "main-lh-i-simulation"
            and x["source_decision_scope"] == "maint003-live-pilot"
            for x in reviews
        )
        records.append(
            {
                "role": role,
                "response_id": receipt["response_id"],
                "tokens": receipt["usage"]["totalTokens"],
                "input_sha256": t["input_sha256"],
                "profile_sha256": t["profile_sha256"],
                "output_decision": t["output"]["decision"],
                "summary": t["output"]["summary"],
                "retained_need_more_data_paths": [
                    "input/snapshot/trade_review_inputs/" + str(n) + "/facts/later_research/result/verdict"
                    for n in range(3)
                ],
            }
        )
    assert all(v["gating"] is False for v in result["background_research_outcome"].values())
    contract = REGISTRY.resolve(recomputed["binding"])
    assert not contract.requires_research and not contract.requires_regime
    executions = {e["task"]["task_key"]: e for e in result["fan_in"]["executions"]}
    strategy = traces["strategy"]["output"]
    if strategy["decision"] in {"DEFER", "NO_TRADE"}:
        assert executions["strategy"]["status"] == "DEFERRED"
        for role in ["pre_trade_critic", "portfolio", "risk_analyst"]:
            assert (
                executions[role]["status"] == "SKIPPED"
                and executions[role]["reason"] == "dependency did not produce a usable artifact"
            )
            assert role not in traces
        assert result["candidate_ready"] is False and result["decision"] == "DEFER"
        reason = "DATA_SUFFICIENT_REAL_ANALYSIS_CHAIN_MANUAL_STRATEGY_SEMANTICS_REQUIRED"
    else:
        # A positive candidate requires manual full-review evidence assessment.
        return {
            **outcome,
            "passed": False,
            "reason": "POSITIVE_CANDIDATE_REQUIRES_ADDITIONAL_INDEPENDENT_PLAN_REVIEW",
            "providers": records,
        }
    outcome.update(
        passed=True,
        reason=reason,
        providers=records,
        fan_in={k: v["status"] for k, v in executions.items()},
        research_window_minutes=[x["sample_minute"] for x in snap["research_quote_window"]["records"]],
        current_quote=snap["quote_records"][0],
        snapshot_at=snap["snapshot_at"],
        review_ready=False,
    )
    return outcome


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    outcomes = [
        review(*latest(folder)) for folder in sorted((BASE / "post-install-natural/runs").iterdir()) if folder.is_dir()
    ]
    passed = {i: [x for x in outcomes if x["instrument"] == i and x.get("passed")] for i in ["DCE.LH2701", "DCE.I2701"]}
    slots = Counter((x["instrument"], x["scheduled_for"]) for x in outcomes if x["eligible"])
    report = {
        "status": "TWO_DISTINCT_POST_RESUME_RUNS_EACH_READY_FOR_MANUAL_FINAL_REVIEW"
        if all(len(x) >= 2 for x in passed.values())
        else "PENDING_MORE_POST_RESUME_NATURAL_EVIDENCE",
        "reviewed_at": datetime.now(UTC).isoformat(),
        "resume_processed_at": RESUMED.isoformat(),
        "counts": {k: len(v) for k, v in passed.items()},
        "post_resume_slot_counts": [{"instrument": k[0], "slot": k[1], "count": v} for k, v in slots.items()],
        "runs": outcomes,
        "overall_ARCH008": "PENDING_NOT_COMPLETE",
        "reviewer": {
            "identity": "/root/resume_independent_review",
            "configured_model": "GPT-6.1 Sol",
            "reasoning_effort": "medium",
            "provider_build": "NOT_EXPOSED",
        },
        "method": "Offline deterministic exact assessment/profile/input and raw provider/fan-in checks; positive candidates explicitly held for further review",
        "production_mutations": 0,
        "real_model_calls": 0,
    }
    args.output.write_text(json.dumps(report, default=str, ensure_ascii=False, indent=2) + "\n")
    print(report["status"], report["counts"])
