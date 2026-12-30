import json
import hashlib
from pathlib import Path
from datetime import datetime, UTC
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry

B = Path("evidence/arch-008/2026-11-16/resumed-validation")
R = B / "independent-review"
policy = json.loads((R / "r6-execution-policy.json").read_text())
registry = StrategyDataRegistry.from_policy(policy)
rows = []
for rid in ["be0d4187-abda-5837-ab08-d7b8ca933add", "d4db09bf-0945-560a-b5a4-6ca2d54dd985"]:
    p = next((B / "strategy7-installed-natural/runs" / rid).glob("*.json"))
    d = json.loads(p.read_text())
    arts = {a["kind"]: a["content"] for a in d["artifacts"]}
    snap = arts["SNAPSHOT"]
    scan = arts["OPPORTUNITY_SCAN"]
    traces = {t["task_key"]: t["content"] for t in d["traces"]}
    assessment = scan["strategy_data_assessment"]
    assert (
        d["trigger_origin"] == "SCHEDULE"
        and d["claim"]["generation"] == 7
        and d["claim"]["config_version"] == "8ed7fff5ee3692de30c74ae48e5ac37e03b75a48903df2dd94eed5c872271119"
    )
    assert (
        scan["strategy_data_policy_sha256"] == digest(policy)
        and registry.assess(assessment["binding"], snap) == assessment
        and assessment["status"] == "DATA_SUFFICIENT"
        and not assessment["gaps"]
    )
    records = []
    for role in ["main_select", "strategy", "main_synthesize"]:
        t = traces[role]
        receipt = t["provider_receipt"]
        assert t["status"] == "COMPLETED" and t["implementation_kind"] == "LLM_PROVIDER" and not t.get("failure_code")
        assert (
            t["input"]["snapshot"] == snap
            and digest(t["input"]) == t["input_sha256"]
            and digest(t["profile"]) == t["profile_sha256"]
        )
        assert (
            receipt["status"] == "completed"
            and receipt["provider_response_observed"]
            and not receipt["timed_out"]
            and receipt["usage"]["totalTokens"] > 0
        )
        reviews = t["input"]["snapshot"]["trade_review_inputs"]
        assert len(reviews) == 3 and all(
            x["facts"]["later_research"]["result"]["verdict"] == "NEED_MORE_DATA" for x in reviews
        )
        assert all(x["instrument"] == snap["instrument"] for x in reviews)
        records.append(
            {
                "role": role,
                "input_sha256": t["input_sha256"],
                "profile_sha256": t["profile_sha256"],
                "response_id": receipt["response_id"],
                "tokens": receipt["usage"]["totalTokens"],
                "output": t["output"],
                "need_more_data_count_in_actual_input": len(reviews),
            }
        )
    s = traces["strategy"]
    assert (
        s["profile"]["config"]["revision"] == 7
        and s["profile_sha256"] == "bf40e89beefbbcb08350363e6aeb8ae26a71f1014167695a4db2bf6919bd4dfd"
    )
    assert s["output"]["decision"] == "DEFER" and s["input"]["upstream"] == {}
    assert all(not x["gating"] for x in scan["background_research_outcome"].values())
    executions = {e["task"]["task_key"]: e for e in scan["fan_in"]["executions"]}
    for role in ["pre_trade_critic", "portfolio", "risk_analyst"]:
        assert (
            executions[role]["status"] == "SKIPPED"
            and executions[role]["reason"] == "dependency did not produce a usable artifact"
            and role not in traces
        )
    rows.append(
        {
            "raw": str(p),
            "raw_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "run_id": rid,
            "instrument": snap["instrument"],
            "created_at": d["created_at"],
            "origin": d["trigger_origin"],
            "status": d["run_status"],
            "assessment": assessment,
            "assessment_recomputed_exact": True,
            "quote_records": snap["research_quote_window"]["records"],
            "providers": records,
            "fan_in": {k: v["status"] for k, v in executions.items()},
            "post_resume_eligible": False,
            "exclusion": "CURRENT_R7_RELEASE_HAS_NO_RESUME_COMMAND; ACCOUNT_REMAINS_PAUSED",
        }
    )
report = {
    "status": "NARROW_PASS_R7_PAUSED_NATURAL_DATA_AND_PROPOSAL_STAGE_SEMANTICS",
    "at": datetime.now(UTC).isoformat(),
    "reviewer": {"configured_model": "gpt-6.1-sol", "reasoning_effort": "medium", "provider_build": "NOT_EXPOSED"},
    "runs": rows,
    "manual_semantic_review": {
        "LH": "Bid9910 unchanged, ask9915→9920 widens spread5→10, imbalance+0.931→-0.127. No supported direction, cost-positive exit or stop distance. Explicitly says deferral not due to absent downstream reviews. Protective condition is market evidence, not review completion.",
        "I": "Bid and ask fall0.5 while displayed depth reverses ask-heavy→bid-heavy. No supported direction, entry/exit or stop distance. Explicitly treats absent downstream reviews as expected and not reason for deferral.",
        "limits": "Both DEFERs have independent factual reasons; mandatory downstream reviews remain mandatory for future eligible candidates. No positive candidate observed, so no actual proposal→review dispatch proven.",
    },
    "post_resume_2_plus_2": "PENDING_NO_R7_RESUME",
    "overall_ARCH008": "PENDING",
    "production_mutations": 0,
    "model_calls": 0,
}
(R / "strategy7-paused-natural-semantic-review.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2) + "\n"
)
print(report["status"])
