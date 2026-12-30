"""Independent task-level acceptance synthesis. No production writes or provider calls."""

import json
import hashlib
from pathlib import Path
from datetime import datetime
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest

R = Path("evidence/arch-007/review")


def load(n):
    return json.loads((R / n).read_text())


full = load("2026-11-02-final-resumed-field-readonly.json")
fresh = load("2026-11-02-final-resumed-freshness-readonly.json")
copies = load("2026-11-02-original-reports-economics-copy-readonly.json")
freeze = load("final-freeze-and-config.json")
packaging = load("packaging-comparison-review.json")
cfg = json.loads(Path(".runtime/arch007-installed-runtime.json").read_text())
registry = json.loads(Path(cfg["expert_registry"]).read_text())
hashes = {**freeze["source_hashes"], **packaging["packaging_source_hashes"]}
source_matches = {p: hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in hashes.items()}
checks = {
    "all_frozen_core_and_packaging_source_hashes": all(source_matches.values()),
    "fixed_postresume_checks": all(
        v for k, v in full["checks"].items() if k not in ["service_RUNNING_fresh", "no_open_outage"]
    ),
    "final_freshness_all_checks": all(fresh["checks"].values()),
    "original_reports_orders_fills_ledger_preserved_and_only_account_daily_roll": copies["all_pass"],
}
authority_cutoff = min(
    datetime.fromisoformat(full["mandate"]["expires_at"]), datetime.fromisoformat(full["mode_binding"]["expires_at"])
)
checks["continuous_activation_matches_existing_authority_cutoff"] = all(
    datetime.fromisoformat(json.loads(Path(cfg[k]).read_text())["activation"]["active_until"]) == authority_cutoff
    for k in ["expert_registry", "full_phase_registry"]
)
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    observed = c.execute(text("select clock_timestamp()")).scalar_one()
    oldleases = [
        dict(r)
        for r in c.execute(
            text(
                "select w.run_id,w.lease_owner,w.lease_expires_at,t.content->'producer_claim' as claim from agent_checkpoint.v3_autonomy_workflow_run w join agent_shadow.expert_trace t using(run_id) where w.run_status='ACTIVE' and w.lease_expires_at>clock_timestamp() and t.task_key='arch007:producer-claim' and (t.content->'producer_claim'->>'generation')::int<9"
            )
        ).mappings()
    ]
    checks["no_live_previous_generation_workflow_lease"] = not oldleases
    run = "002309a6-4278-5d4d-b234-ccd082d60012"
    workflow = dict(
        c.execute(
            text(
                "select run_id,trigger_origin,run_status,created_at,trigger_payload from agent_checkpoint.v3_autonomy_workflow_run where run_id=:id"
            ),
            {"id": run},
        )
        .mappings()
        .one()
    )
    traces = [
        dict(r)
        for r in c.execute(
            text("select task_key,content from agent_shadow.expert_trace where run_id=:id"), {"id": run}
        ).mappings()
    ]
    snapshot = c.execute(
        text("select content from agent_shadow.artifact where run_id=:id and kind='SNAPSHOT'"), {"id": run}
    ).scalar_one()
    pin = next(t["content"] for t in traces if t["task_key"] == "arch007:producer-claim")
    receipts = {}
    for row in traces:
        t = row["content"]
        if t.get("implementation_kind") != "LLM_PROVIDER":
            continue
        p = ExpertProfile(**t["profile"]["config"])
        entry = registry["profiles"][p.role]
        receipt = t["provider_receipt"]
        identity = entry["qualification"]["profile"]
        replay = invoke(p, t["input"], lambda request, receipt=receipt: receipt, profile_payload=identity)
        receipts[p.role] = {
            "trace_status": t["status"],
            "provider_status": receipt["status"],
            "frozen_receipt_replay": replay["status"],
            "same_output": replay.get("output") == t.get("output"),
            "exact_qualified_identity": identity == t["profile"] and entry["config"] == t["profile"]["config"],
            "input_digest_matches": digest(t["input"]) == t["input_sha256"],
            "same_snapshot_riskfacts": t["input"].get("snapshot", {}).get("risk_facts") == snapshot.get("risk_facts"),
            "response_id": receipt["response_id"],
            "output": t["output"],
        }
    checks["automatic_g9_ACCOUNT_postresume_chain"] = (
        workflow["trigger_origin"] == "ACCOUNT"
        and workflow["run_status"] == "DEFERRED"
        and workflow["created_at"] > datetime.fromisoformat(full["canonical_resume_completion"]["processed_at"])
    )
    checks["g9_ACCOUNT_pin_exact"] = (
        pin["implementation_kind"] == "DETERMINISTIC_PRODUCER_FENCE"
        and pin["producer_claim"]["generation"] == 9
        and pin["producer_claim"]["config_version"] == cfg["config_version"]
    )
    checks["g9_ACCOUNT_actual_llm_receipts"] = set(receipts) == {
        "main_select",
        "main_synthesize",
        "market_regime",
    } and all(
        v["trace_status"] == v["frozen_receipt_replay"] == "COMPLETED"
        and v["provider_status"] == "completed"
        and all(
            v[k] for k in ["same_output", "exact_qualified_identity", "input_digest_matches", "same_snapshot_riskfacts"]
        )
        for v in receipts.values()
    )
criteria = [
    {
        "criterion": "Single stable account/scope producer; stale leases and queued old proposals fenced",
        "accepted": True,
        "evidence": [
            "source-review.json",
            "2026-11-02-final-resumed-field-readonly.json",
            "2026-11-02-g9-old-lease-readonly.json",
        ],
        "facts": "g9 internal-main sole binding; legacy route rejects PRODUCER_FENCE_STALE; 1489 revoked old research EXPIRED; no previous-generation live lease; original producer concurrency/lease tests retained.",
    },
    {
        "criterion": "No duplicate OPEN; shared risk/account/order/fill/ledger truth",
        "accepted": True,
        "evidence": [
            "health-increment-review.json",
            "2026-11-02-final-resumed-field-readonly.json",
            "2026-11-02-original-reports-economics-copy-readonly.json",
        ],
        "facts": "One account risk authority ceiling1000, no active HELD; cash999872.61775/realized-105/fees22.38225; zero lots/working orders, original2orders/2fills/3ledger preserved. No naturally positive trade claimed.",
    },
    {
        "criterion": "Same-source shadow comparison",
        "accepted": True,
        "evidence": ["packaging-comparison-review.json"],
        "facts": "Historical old TRADE vs true new provider DEFER, exact source and zero shadow orders; not a current opportunity or dual production writer.",
    },
    {
        "criterion": "No lost review/report/old work; checkpoint separate",
        "accepted": True,
        "evidence": [
            "2026-11-02-original-reports-economics-copy-readonly.json",
            "2026-11-02-final-resumed-field-readonly.json",
        ],
        "facts": "Original1review/16daily/5weekly rows exact in original columns, current1/18/6; original10work all fields and1499transfer preserved. Account original-row only daily_trading_date rolls Oct22=>Nov3 matching exact consumed market trading date; do not claim full original account byte equality.",
    },
    {
        "criterion": "Independent protection and durable recovery",
        "accepted": True,
        "evidence": [
            "source-review.json",
            "health-increment-review.json",
            "scheduler-event-increment-review.json",
            "2026-11-02-final-resumed-field-readonly.json",
            "2026-11-02-final-resumed-freshness-readonly.json",
        ],
        "facts": "Current3independent workers and fresh service/Q4; deterministic held-position protection proven by original isolated failure/restart tests. Field cutover flat; no live-position continuity or full day claimed.",
    },
    {
        "criterion": "Rollback defaults PAUSED_NEW_OPEN",
        "accepted": True,
        "evidence": [
            "active-rollback-paused-production-readonly.json",
            "shadow-rollback-production-readonly.json",
            "2026-11-02-refresh-candidate-independent-review.json",
        ],
        "facts": "Actual g2/g3/g4 and g5/g6/g7 rollback rehearsals under accountpause preserve economy; new official apply g7=>g8PAUSED; g9ACTIVE only after reviewed newsource naturalMain, then canonical owner resume.",
    },
    {
        "criterion": "Correct Bot and durable delivery",
        "accepted": True,
        "evidence": [
            "installed-bot26-correction-review.json",
            "2026-11-02-refresh-independent-baseline.json",
            "2026-11-02-final-resumed-field-readonly.json",
        ],
        "facts": "Dedicated futures-agent-os8315d4a6-5a65-4035-9b0b-80bde801988f; original26/WHY field proof preserved; original99SENT rows unchanged with134SENT at final fixed read. Newpending/lease-expired unacknowledged pulls remain protocol work, not lostmessages or SENT. Pull-only; no providerACK/userread claim.",
    },
    {
        "criterion": "Final current runtime/natural Main/canonical owner resume",
        "accepted": True,
        "evidence": [
            "2026-11-02-refresh-candidate-independent-review.json",
            "2026-11-02-final-resumed-field-readonly.json",
            "2026-11-02-final-resumed-freshness-readonly.json",
        ],
        "facts": "Same14profiles legitimately requalified against current official runner; new bundle/config/mode preserves account/scope/AG1lot/risk1000/Dec1cutoff; final nested JIT and exact true provider chains. Actual canonical resume task+command COMPLETED effective22:45:43; currentg9ACTIVE/unpaused/stopnull. New automatic postresumeACCOUNT chain also three trueLLM completed, explicitlyg9 pin.",
    },
]
o = {
    "task": "ARCH-007",
    "observed_at": str(observed),
    "verdict": "ACCEPT_ARCH007_TASK_ACCEPTANCE_WITH_EXPLICIT_EVIDENCE_SCOPE"
    if all(checks.values())
    else "REJECT_ARCH007_TASK_ACCEPTANCE",
    "independent_recommendation": "Root may mark ARCH007 COMPLETE after final routine secret-scan PASS and ROADMAP/HANDOFF/acceptance reconciliation; ARCH008 remains PLANNED.",
    "reviewer": full["reviewer"],
    "production_writes": False,
    "service_operations": False,
    "new_provider_calls": False,
    "bot_operations": False,
    "checks": checks,
    "fixed_check_count": len(full["checks"]),
    "fresh_check_count": len(fresh["checks"]),
    "fresh_observed_at": fresh["observed_at"],
    "source_hash_checks": source_matches,
    "acceptance_mapping": criteria,
    "postresume_g9_automatic_ACCOUNT_chain": {
        "workflow": workflow,
        "producer_pin": pin,
        "receipt_replays": receipts,
        "riskfacts": snapshot.get("risk_facts"),
    },
    "previous_generation_live_leases": oldleases,
    "evidence_hashes": {
        str(R / n): hashlib.sha256((R / n).read_bytes()).hexdigest()
        for n in [
            "2026-11-02-final-resumed-field-readonly.json",
            "2026-11-02-final-resumed-freshness-readonly.json",
            "2026-11-02-original-reports-economics-copy-readonly.json",
        ]
    },
    "verification_method": full["independent_runner_observation"],
    "testing": "Final core35 plus9packaging frozen source unchanged. Prior final make check1275contract and independent producer/full-phase/health/event/ownerfacts/JIT/channel checks apply to this unchanged source; no new business source or relaxed gate. Actual14role current-runner qualification and exact receipt verification additionally complete.",
    "accepted_draft": "2026-11-02/acceptance-draft.json eightcriterion mapping is materially correct; pending statuses must be reconciled with final evidence; no false full naturalpositive pipeline claim found.",
    "limitations": [
        "ARCH008 full trading day not executed or accepted; no complete naturally positive trade-to-review pipeline claimed.",
        "No real money/order routing; no OHLCV/volume/OI fabrication; no forced workflow/intent/permit.",
        "Explicit role activations expire after1440minutes; no automatic authority renewal or legacy fallback.",
        "Runtime fresh gates are transient: two observations failed heartbeat/outage and were retained; final22:49:25 observation passes current thresholds. Owner guards still enforce every current admission.",
        "Independent repeated two-second --version review probes timed out transiently; final identity review used one observed officialversion per readonly snapshot and recomputed every file/role hash. Product source/two-second guard unchanged.",
        "No all-notifications-delivered assertion; newerpending may remain, highest proven delivery SENT.",
        "User-requested automatic backtesting is not newly established by007; no unsupported auto-backtest claim.",
    ],
}
(R / "2026-11-02-final-task-independent-review.json").write_text(json.dumps(o, indent=2, default=str) + "\n")
print(
    json.dumps(
        {
            "verdict": o["verdict"],
            "checks": checks,
            "source_hash_count": len(source_matches),
            "fixed_check_count": o["fixed_check_count"],
        },
        indent=2,
    )
)
assert all(checks.values())
