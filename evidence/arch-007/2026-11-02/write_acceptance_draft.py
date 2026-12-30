"""Evidence-only ARCH007 acceptance draft; never asserts field completion."""

import json
from pathlib import Path
from datetime import UTC, datetime

B = Path("evidence/arch-007/2026-11-02")
ROOT = Path.cwd()
OLD = ROOT / "evidence/arch-007/2026-10-30"
REV = ROOT / "evidence/arch-007/review"


def refs(*paths):
    for p in paths:
        assert (ROOT / p).exists(), p
    return list(paths)


o = {
    "task": "ARCH-007",
    "status": "IN_PROGRESS",
    "field_status": "PENDING",
    "task_complete": False,
    "updated_at": datetime.now(UTC).isoformat(),
    "scope": "Controlled internal autonomous simulation cutover only; ARCH008 remains PLANNED",
    "implementation_model": {
        "requested": "gpt-6.1-sol",
        "reasoning_effort": "medium",
        "identity": "/root/arch007_finish",
        "provider_runtime_metadata": "NOT_EXPOSED",
    },
    "independent_review_model": {
        "requested": "gpt-6.1-sol",
        "reasoning_effort": "medium",
        "identity": "/root/arch007_review",
        "provider_runtime_metadata": "NOT_EXPOSED",
    },
    "product_main": {"model": "gpt-6.1-sol", "reasoning_effort": "low"},
    "boundary": {
        "research_and_simulation_only": True,
        "real_order_routing": False,
        "instrument": "SHFE.AG2612",
        "maximum_lots": 1,
        "risk_budget": "1000",
        "delivery_cutoff": "2026-11-30T16:00:00+00:00",
        "bot_name": "futures-agent-os",
        "bot_id": "8315d4a6-5a65-4035-9b0b-80bde801988f",
    },
    "acceptance_mapping": [
        {
            "criterion": "Stable account + decision scope has one cross-version producer; stale leases and queued proposals fenced",
            "mechanism_status": "PROVEN_SOURCE_TESTS_AND_PREVIOUS_FIELD",
            "current_final_field_status": "PENDING",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/implementation.json",
                "evidence/arch-007/review/source-review.json",
                "evidence/arch-007/2026-10-30/production-readonly-fence-probe.json",
                "evidence/arch-007/review/paused-deployed-stage-verdict.json",
            ),
            "final_requirement": "Independent readback proves new generation/config is sole producer and legacy route remains rejected.",
        },
        {
            "criterion": "No duplicate opening; shared owner risk/account/order/fill/ledger invariants preserved",
            "mechanism_status": "PROVEN_ISOLATED_AND_PRIOR_PAUSED_FIELD",
            "current_final_field_status": "PENDING",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/producer-tests-final.log",
                "evidence/arch-007/review/final-producer-fullphase-independent.log",
                "evidence/arch-007/2026-10-30/existing-account-economic-scope.json",
                "evidence/arch-007/review/active-rollback-paused-production-readonly.json",
            ),
            "final_requirement": "Post-switch/resume economics and orders/filled ledger compared to frozen baseline; deterministic owner remains authority.",
        },
        {
            "criterion": "Historical same-source shadow comparison and zero shadow orders",
            "mechanism_status": "PROVEN_WITH_EXPLICIT_HISTORICAL_SCOPE",
            "current_final_field_status": "HISTORICAL_COMPARISON_COMPLETE",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/historical-shadow-comparison.json",
                "evidence/arch-007/review/packaging-comparison-review.json",
            ),
            "limitation": "Historical old Bot TRADE versus real new Main DEFER, not current opportunity or simultaneous second writer.",
        },
        {
            "criterion": "Old work drained/revoked/classified; no lost review/report or business/checkpoint conflation",
            "mechanism_status": "PROVEN_PRIOR_FIELD",
            "current_final_field_status": "PENDING_FINAL_PRESERVATION_READBACK",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/legacy-work-and-outage-inventory.json",
                "evidence/arch-007/review/paused-deployed-stage-verdict.json",
                "evidence/arch-007/review/2026-11-02-refresh-independent-baseline.json",
            ),
            "facts": "1499 legacy transfers classified; 10 old report/comparison work retained, completed review/report facts preserved. Final reviewer compares exact original rows after refresh.",
        },
        {
            "criterion": "Protection independent of model/Bot, recovery/event assembly durable and no blind old-version fallback",
            "mechanism_status": "PROVEN_SOURCE_AND_ISOLATED_RECOVERY_TESTS",
            "current_final_field_status": "PENDING_FINAL_WORKER_SERVICE_READBACK",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/scheduler-events-implementation.json",
                "evidence/arch-007/review/scheduler-event-increment-review.json",
                "evidence/arch-007/review/health-increment-review.json",
                "evidence/arch-007/2026-10-30/installed-background-workers.json",
            ),
            "limitation": "Current cutover is flat; no claim of a live-position restart or ARCH008 full trading day.",
        },
        {
            "criterion": "Rollback defaults pause new OPEN and preserves protection/manual control",
            "mechanism_status": "PROVEN_PRIOR_FIELD_ALL_TRANSITIONS_CONTROL_PAUSED",
            "current_final_field_status": "PENDING_FINAL_READY_AND_CANONICAL_RESUME",
            "evidence": refs(
                "evidence/arch-007/review/shadow-rollback-production-readonly.json",
                "evidence/arch-007/review/active-rollback-paused-production-readonly.json",
            ),
            "facts": "g2SHADOW→g3PAUSED_NEW_OPEN→g4SHADOW; g5ACTIVE→g6PAUSED_NEW_OPEN→g7ACTIVE all with account paused, zero exposure and same economics. New apply defaults g8PAUSED_NEW_OPEN; no old trader restoration.",
        },
        {
            "criterion": "Correct Bot delivery and old routines paused; offline work continues",
            "mechanism_status": "PROVEN_CHANNEL_FIELD_WITH_DELIVERY_LIMITS",
            "current_final_field_status": "PENDING_FINAL_RECEIPT_PRESERVATION_READBACK",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/bot-old-routines-inventory-ax.txt",
                "evidence/arch-007/2026-10-30/installed-bot-corrected-26-receipts.json",
                "evidence/arch-007/review/installed-bot26-correction-review.json",
                "evidence/arch-007/review/2026-11-02-refresh-independent-baseline.json",
            ),
            "facts": "Correct dedicated Bot 26 actual SENT + corrected inherited labels + actual WHY established Oct30; Nov2 independent baseline 99 SENT preserved, not 99 new explicit UI reads. Pull only; provider acknowledgement/user read not inferred.",
        },
        {
            "criterion": "Final installed natural Main and canonical owner readiness/resume",
            "mechanism_status": "FINAL_SOURCE_TESTS_COMPLETE_FIELD_NOT_YET_ACCEPTED",
            "current_final_field_status": "PENDING",
            "evidence": refs(
                "evidence/arch-007/2026-10-30/owner-research-implementation.json",
                "evidence/arch-007/review/owner-research-increment-review.json",
                "evidence/arch-007/2026-10-30/jit-research-semantics-implementation.json",
                "evidence/arch-007/review/jit-research-semantics-review.json",
                "evidence/arch-007/review/2026-11-02-jit-current-production-readonly.json",
            ),
            "final_requirement": "New exact-identity natural workflow uses canonical owner Portfolio/Risk snapshots and NOT_EVALUATED/JIT_ON_COMPLETE_INTENT semantics, actual provider completed traces, fresh current exact AG Q4; independent resume-ready then canonical g9ACTIVE/operator resume readback.",
        },
    ],
    "current_refresh": {
        "reason": "Scoped activation expired Oct31; current runner version changed from 0.165.0-alpha.1.2 to 0.166.0-alpha.5.1; runner binary hash same, exact identity still differs and requires legitimate requalification.",
        "qualification": "14 current-runner real provider COMPLETED with same model/effort/profile config/role/prompt/schema/tools/60s/20k budget; frozen historical research context only.",
        "retry": {
            "role": "execution_advisor",
            "first": "provider failed, usage None, no final text, not timed out; exact underlying cause NOT_EXPOSED",
            "bounded_same_model_retry_count": 1,
            "retry_result": "COMPLETED",
            "original_receipt": "evidence/arch-007/2026-11-02/execution-advisor-first-failure.json",
            "model_switched": False,
        },
        "candidate_review": "35 checks ACCEPT_CANDIDATE_FOR_ROOT_GUARDED_PAUSED_APPLY",
        "run_versions_sha256": "fdf9d2a54813bdf6fadb3c1ac5155daa3a234886140884d303ca7c75b07686a6",
        "config_version": "c82c6064535e7cc9b2d4353f6a22a017447c86796ff01479716257707708a971",
        "scope_preserved": True,
        "role_activation_minutes": 1440,
        "evidence": refs(
            "evidence/arch-007/2026-11-02/current-role-assessment.json",
            "evidence/arch-007/2026-11-02/refresh-candidate-verification.json",
            "evidence/arch-007/review/2026-11-02-refresh-candidate-independent-review.json",
            "evidence/arch-007/2026-11-02/refresh-candidate-file-hashes.json",
        ),
        "deployed_stage_reported_by_root": {
            "producer": "internal-main",
            "generation": 8,
            "state": "PAUSED_NEW_OPEN",
            "account_paused": True,
            "main_pid": 66125,
            "learning_pid": 67283,
            "delivery": "reloaded; final readback pending",
        },
        "note": "Root-reported stage is not independently accepted final production proof.",
    },
    "validation": {
        "frozen_source": "Final35 source hashes unchanged; final frozen source make check passed1275contract; copied durable log/provenance in Nov2 evidence. No new business source change in this refresh.",
        "evidence": refs(
            "evidence/arch-007/2026-11-02/frozen-source-check-provenance.json",
            "evidence/arch-007/2026-11-02/frozen-source-make-check-20261030.log",
            "evidence/arch-007/review/jit-research-semantics-frozen-final.log",
        ),
        "targeted": "37 event/recovery/health/producer/scope;50 ownerfacts;55 finalJIT;11 legacychannel; relevant implementation and independent logs retained, not additive unique test totals.",
    },
    "field_pending": [
        "New production PID fresh Q4/heartbeat and current role qualifications active",
        "Natural new-version Main actual completed provider traces with correct ownerfacts/JIT input",
        "Independent current ready verdict, newconfig exclusive producer and preserved old rows/economics/99 SENT receipts",
        "Canonical expectedgeneration8 transition to g9ACTIVE; canonical owner resume and final paused=false readback",
        "Final independent post-resume review, final acceptance and ROADMAP/HANDOFF update",
    ],
    "limitations": [
        "Only ARCH007; ARCH008 full trading day/required field trade-review evidence remains separate and PLANNED.",
        "No manufactured trade, workflow, permit or forced positive model output. NO_TRADE/DEFER is valid evidence within stated scope.",
        "JIT health false history is retained under last_admission_evaluation; current intent NOT_EVALUATED is not admission approval.",
        "Role activation has explicit1440minute expiry; no automatic renewal or legacy fallback added.",
        "Channel remains pull-only; RECORDED, SENT, providerACK and USERREAD are distinct.",
        "No deployment, service control, authority apply or resume by this evidence-writing worker.",
    ],
}
(B / "acceptance-draft.json").write_text(json.dumps(o, indent=2) + "\n")
print("IN_PROGRESS draft written; criteria", len(o["acceptance_mapping"]))
