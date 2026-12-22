"""Read-only deterministic future activation applicability probe; no provider calls."""

import json
from pathlib import Path
from datetime import datetime, timedelta, UTC
from futures_agent_os.agent_orchestration.arch_experts import ExpertRegistry
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseRegistry

R = Path("evidence/arch-007/review")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
v = json.loads(Path("evidence/arch-007/2026-11-02/producer-refresh-candidate.json").read_text())
cutoff = datetime.fromisoformat(v["expires_at"])
results = {}
for kind, cls in [("expert_registry", ExpertRegistry), ("full_phase_registry", FullPhaseRegistry)]:
    root = json.loads(Path(cfg[kind]).read_text())
    until = datetime.fromisoformat(root["activation"]["active_until"])
    when = until + timedelta(microseconds=1)
    role = "main_select" if kind == "expert_registry" else "strategy_plan"
    try:
        if kind == "expert_registry":
            cls(Path(cfg[kind])).resolve(
                role, {"account_id": cfg["account_id"], "decision_scope": cfg["decision_scope"]}, when
            )
        else:
            cls(Path(cfg[kind])).resolve(
                role,
                account_id=cfg["account_id"],
                decision_scope=cfg["decision_scope"],
                strategy_ref=cfg["strategy_ref"],
                now=when,
            )
    except ValueError as e:
        failure = str(e)
    else:
        failure = "UNEXPECTED_ACCEPT"
    results[kind] = {
        "active_until": until.isoformat(),
        "test_at": when.isoformat(),
        "mandate_cutoff": cutoff.isoformat(),
        "mandate_still_valid": when < cutoff,
        "actual_registry_refusal": failure,
    }
o = {
    "task": "ARCH-007",
    "observed_at": datetime.now(UTC).isoformat(),
    "verdict": "BLOCK_ARCH007_COMPLETION_UNTIL_ACTIVATION_MATCHES_CONTINUOUS_AUTHORITY",
    "priority": "P1",
    "reviewer": {
        "requested_model": "gpt-6.1-sol",
        "requested_reasoning_effort": "medium",
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
        "identity": "/root/arch007_review",
    },
    "requirement": {
        "file": "docs/SYSTEM-ARCHITECTURE-RESTORATION-PLAN.md",
        "section": "3",
        "line": 86,
        "quote": "保持用户 2026-10-12 移除人为逐交易日续批的决定；不新加每日总暂停或续批。",
    },
    "finding": "Both mandatory role registries expire after1440minutes even while installed Mandate/Mode scope continues to Dec1. Current activation makes subsequent Main/full-plan work DEFER until an operator reactivates it. This is an additional recurring human activation gate incompatible with the agreed continuous bounded autonomy; merely documenting expiry as limitation does not satisfy007.",
    "reproduction": results,
    "prior_field_facts_remain_valid": True,
    "prior_task_acceptance_withdrawn": "2026-11-02-final-task-independent-review.json previously treated1440expiry as a nonblocking limitation; this was too broad and is superseded by this design-level finding.",
    "minimal_remediation": [
        "Add an explicit installed-scoped absolute activation end that is bounded by the already approved current authority cutoff, not automatic renewal. Same14qualified model/prompt/schema/tool/profile identities and same account/scope/strategy.",
        "Read/validate the existing installed authority identity and cutoff, reject mismatched account/scope/strategy, past deadlines or any end later than approved Dec1 cutoff. Retain temporary minute-bound SHADOW qualification activation where applicable.",
        "Tests must prove mandatory role resolution after24h remains applicable until existing cutoff; exact cutoff/beyond must refuse; mismatches and expired/out-of-bound authority fail closed. Keep profile qualification/bundle/execution/risk invariants.",
        "Root must pause/control and guarded stop before changing frozen activation registries; independently reviewed configuration/generation transition, guarded start/current source/Main and canonical resume readback required. No current field record is fabricated or reclassified.",
    ],
    "task_complete": False,
    "production_writes": False,
    "provider_calls": False,
}
(R / "2026-11-02-activation-continuity-design-gap.json").write_text(json.dumps(o, indent=2) + "\n")
p = R / "2026-11-02-final-task-independent-review.json"
old = json.loads(p.read_text())
old["previous_verdict_before_design_recheck"] = old["verdict"]
old["verdict"] = "SUPERSEDED_NOT_ACCEPTED_ACTIVATION_CONTINUITY_GAP"
old["independent_recommendation"] = (
    "Do not mark007COMPLETE. Close P1 activation-continuity design gap and independently revalidate changed source/deployment before final task acceptance."
)
old["superseded_by"] = "2026-11-02-activation-continuity-design-gap.json"
old["checks"]["continuous_authority_no_recurring_daily_activation"] = False
p.write_text(json.dumps(old, indent=2, default=str) + "\n")
print(json.dumps({"verdict": o["verdict"], "reproduction": results}, indent=2))
