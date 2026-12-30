"""Offline review of frozen retained natural-run JSON; no DB/network/model calls."""

import json
import hashlib
from pathlib import Path
from collections import Counter
from datetime import datetime, UTC
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry
from futures_agent_os.agent_orchestration.arch_shadow import digest

base = Path("evidence/arch-008/2026-11-16/resumed-validation")
selected = ["adc99", "dfbbe", "666807", "92a598"]
out = []
for prefix in selected:
    f = next(next((base / "pre-install-natural-readback/runs").glob(prefix + "*")).glob("*.json"))
    raw = json.loads(f.read_text())
    arts = {a["kind"]: a["content"] for a in raw["artifacts"]}
    result = arts["OPPORTUNITY_SCAN"]
    assert raw["trigger_origin"] in {"SCHEDULE", "MARKET"}
    assert raw["claim"]["generation"] == 5
    traces = {t["task_key"]: t["content"] for t in raw["traces"]}
    snap = traces["main_select"]["input"]["snapshot"]
    reg = StrategyDataRegistry.from_policy(result["execution_policy"])
    recomputed = reg.assess(result["strategy_data_assessment"]["binding"], snap)
    assert recomputed == result["strategy_data_assessment"], (recomputed, result["strategy_data_assessment"])
    assert recomputed["status"] == "DATA_SUFFICIENT" and recomputed["gaps"] == []
    assert not reg.resolve(recomputed["binding"]).requires_research
    assert not reg.resolve(recomputed["binding"]).requires_regime
    checked = []
    for role in ["main_select", "strategy", "main_synthesize"]:
        t = traces[role]
        receipt = t["provider_receipt"]
        assert t["status"] == "COMPLETED" and t["implementation_kind"] == "LLM_PROVIDER"
        assert (
            receipt["status"] == "completed"
            and receipt["timed_out"] is False
            and receipt["provider_response_observed"] is True
        )
        assert receipt["model"] == "gpt-6.1-sol" and receipt["reasoning_effort"] == "low"
        assert t["input_sha256"] == digest(t["input"])
        assert receipt["usage"]["totalTokens"] > 0
        reviews = t["input"]["snapshot"]["trade_review_inputs"]
        assert len(reviews) == 3
        assert all(r["facts"]["later_research"]["result"]["verdict"] == "NEED_MORE_DATA" for r in reviews)
        checked.append(
            {
                "role": role,
                "response_id": receipt["response_id"],
                "status": t["status"],
                "tokens": receipt["usage"]["totalTokens"],
                "raw_need_more_data_paths": [
                    "input/snapshot/trade_review_inputs/" + str(i) + "/facts/later_research/result/verdict"
                    for i in range(3)
                ],
                "input_sha256_verified": True,
                "summary": t["output"]["summary"],
            }
        )
    assert traces["strategy"]["output"]["decision"] in {"DEFER", "NO_TRADE"}
    executions = {e["task"]["task_key"]: e for e in result["fan_in"]["executions"]}
    assert executions["strategy"]["status"] == "DEFERRED"
    for role in ["pre_trade_critic", "portfolio", "risk_analyst"]:
        assert executions[role]["status"] == "SKIPPED" and role not in traces
        assert executions[role]["reason"] == "dependency did not produce a usable artifact"
    assert result["candidate_ready"] is False and result["decision"] == "DEFER"
    assert result["internal_runtime"] == {"outcome": "DEFER", "reason": "FULL_PLAN_PHASE_REQUIRED"}
    out.append(
        {
            "run_id": raw["run_id"],
            "origin": raw["trigger_origin"],
            "scheduled_for": raw["trigger_payload"]["scheduled_for"],
            "instrument": snap["instrument"],
            "raw_ref": str(f),
            "raw_sha256": hashlib.sha256(f.read_bytes()).hexdigest(),
            "binding": recomputed["binding"],
            "assessment_recomputed_exact": True,
            "contract_sha256": recomputed["contract_sha256"],
            "providers": checked,
            "fan_in": {k: v["status"] for k, v in executions.items()},
            "summary": result["summary"],
        }
    )
audit = json.loads((base / "pre-install-natural-readback/audit.jsonl").read_text().splitlines()[0])
slots = Counter((a["instrument"], a["created_at"][:16]) for a in audit["analyses"])
assert all(v == 1 for v in slots.values())
report = {
    "status": "ACCEPT_INSTALLED_STRATEGY_DATA_DECOUPLING_SUBITEM_ONLY",
    "reviewed_at": datetime.now(UTC).isoformat(),
    "reviewer": {
        "identity": "/root/resume_independent_review",
        "configured_model": "GPT-6.1 Sol",
        "reasoning_effort": "medium",
        "provider_build": "NOT_EXPOSED",
    },
    "mode": "OFFLINE_REVIEW_OF_RETAINED_PERSISTED_NATURAL_RUNS_NOT_CONTINUOUS_WATCH",
    "selected_runs": out,
    "observed_sample_slot_uniqueness": dict(
        count=len(slots),
        all_unique=True,
        limitation="Frozen 12-run retained sample only; not unbounded database uniqueness proof",
    ),
    "retained_failures": [
        {
            "run_id": a["run_id"],
            "instrument": a["instrument"],
            "failures": a["failures"],
            "assessment": a["assessment"].get("status"),
        }
        for a in audit["analyses"]
        if a["failures"]
    ],
    "limitations": [
        "Installed predeadline source only; no new candidate installation or provider stability proof",
        "All selected Strategy outputs DEFER, required reviews legitimately skipped; no claimed PASS reviews/candidate/order",
        "NO_ELIGIBLE_CANDIDATE/absent protected intent does not establish strategy profitability",
        "Not full trading-day continuous observation, no claim for unsampled paused interval",
        "Overall ARCH-008 remains PENDING; natural trade/learning/full acceptance not established",
    ],
}
(base / "independent-review/pre-install-natural-decoupling-review.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2) + "\n"
)
print(
    "PASS: four natural runs / exact assessment replay / 12 actual provider receipts / old research input path / dependent skip; four retained failed runs preserved"
)
