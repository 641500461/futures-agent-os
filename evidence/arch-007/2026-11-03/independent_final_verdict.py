"""Independent ARCH007 final acceptance, links raw reviewed evidence; readonly production."""

import json
import hashlib
from pathlib import Path
from sqlalchemy import create_engine, text

B = Path("evidence/arch-007/2026-11-03")
R = Path("evidence/arch-007/review")


def read(p):
    return json.loads(p.read_text())


static = read(B / "independent-current-11.json")
fresh = read(B / "independent-immediate-11-resumed.json")
copy = read(B / "independent-original-reports-economics-copy-readonly.json")
work = read(B / "independent-original-work-receipts.json")
source = read(R / "2026-11-02-continuous-activation-source-candidate-independent-review.json")
old = read(R / "2026-11-02-final-task-independent-review.json")
cfg = read(Path(".runtime/arch007-installed-runtime.json"))
E = create_engine(
    "postgresql+psycopg://qiu@/fao_grok_simulation?host=/tmp",
    connect_args={"options": "-c default_transaction_read_only=on"},
)
with E.connect() as c:
    cmd = dict(
        c.execute(
            text("select * from fao.grok_operator_command where request_id='arch007-continuous-resume-20261103-v2'")
        )
        .mappings()
        .one()
    )
    task = dict(
        c.execute(text("select * from fao.grok_operator_task where request_id=:id"), {"id": cmd["request_id"]})
        .mappings()
        .one()
    )
    now = c.execute(text("select clock_timestamp()")).scalar_one()
chains = [
    p
    for p in static["natural_new_chains"]
    if p["workflow"]["trigger_origin"] == "ACCOUNT"
    and p["producer_pin"]["producer_claim"]["generation"] == 11
    and p["producer_pin"]["producer_claim"]["config_version"] == cfg["config_version"]
    and p["workflow"]["created_at"] > str(cmd["processed_at"])
]
checks = {
    "source49_and_candidate5_static_deployed_checks": all(static["checks"].values()),
    "source_continuity_review33": all(source["checks"].values()),
    "immediate_resumed_field_checks": all(fresh["checks"].values()),
    "original_reports_economics_copy": copy["all_pass"],
    "original_work_and_receipts": work["all_pass"],
    "canonical_resume_command_task_completed": cmd["status"] == task["status"] == "COMPLETED"
    and cmd["command"] == "resume"
    and cmd["result"]["paused"] is False,
    "g11_postresume_natural_ACCOUNT_real_chain": any(
        {"main_select", "main_synthesize"} <= set(p["provider"])
        and all(v["valid"] for v in p["provider"].values())
        and p["snapshot"]["risk_facts"]["control"]["paused"] is False
        and p["snapshot"]["risk_facts"]["producer"]["generation"] == 11
        for p in chains
    ),
}
mapping = old["acceptance_mapping"]
for item in mapping:
    criterion = item["criterion"]
    if "Single stable" in criterion:
        item["facts"] = (
            "Sole internal-main account/scope binding now generation11; same newconfig4323, legacy route rejected, original1489research revoked, original1499IDs retained, no prior-generation live lease."
        )
    elif "No duplicate" in criterion:
        item["facts"] = (
            "Economic cash/PnL/fees and original2orders/2fills/3ledger unchanged, zero exposure. Deterministic risk authority/scope unchanged; no naturally positive trade claimed."
        )
    elif "No lost" in criterion:
        item["facts"] = (
            "Original1review/16daily/5weekly COPY columns exact, current1/18/6. Original10pending work everyfield exact; current13preserved work includes new3reports. Account originalcolumns only canonical trading-date roll Nov3."
        )
    elif "Independent protection" in criterion:
        item["facts"] = (
            "Actual new unique main20335/learning29233/delivery29647, currentQ4 and fresh heartbeat/nooutage. Existing isolated protection/recovery tests retained. Field switch flat; no field held-position continuity claim."
        )
    elif "Rollback" in criterion:
        item["facts"] = (
            "Original paused rollback rehearsals retained. Final officialtransition g9ACTIVE=>g10PAUSED_NEW_OPEN/newconfig4323=>g11ACTIVE with accountpaused throughout deployment, then canonical resume; no oldbinary rollback."
        )
    elif "Correct Bot" in criterion:
        item["facts"] = (
            "Only futures-agent-os8315d4a6-5a65-4035-9b0b-80bde801988f. All134SENT receipts exact payloadhash; original10receipts unchanged. Pending remains durable, no providerACK/USERREAD/all-delivered assertion."
        )
    elif "Final current" in criterion:
        item["facts"] = (
            "New20335 deployed current continuous roles through existingDec1authority cutoff; fourteen exact profiles/receipts resolve now and +2days. NewnaturalMain realprovider traces and nestedJIT ownerfacts; actual g11 canonical resume command/task COMPLETED, currentACTIVE/unpaused and g11postresumeACCOUNT chain realcompleted."
        )
    item["current_evidence"] = [
        "independent-current-11.json",
        "independent-immediate-11-resumed.json",
        "independent-original-reports-economics-copy-readonly.json",
        "independent-original-work-receipts.json",
    ]
o = {
    "task": "ARCH-007",
    "observed_at": str(now),
    "reviewer": static["reviewer"],
    "production_writes": False,
    "service_operations": False,
    "new_provider_calls": False,
    "bot_operations": False,
    "checks": checks,
    "verdict": "ACCEPT_ARCH007_TASK_ACCEPTANCE" if all(checks.values()) else "NOT_READY",
    "independent_recommendation": "Root may mark ARCH007 COMPLETE and update ROADMAP/HANDOFF after all checks true; ARCH008 remains PLANNED.",
    "acceptance_mapping": mapping,
    "canonical_resume": {"command": cmd, "task": task},
    "postresume_g11_ACCOUNT_chains": chains,
    "review_methods": static["runner_observation"],
    "test_evidence": {
        "final_make_check": "evidence/arch-007/2026-11-02/continuous-activation-make-check-complete.log",
        "results": "1280contract/20property/1unit/2schema, format575/lint/mypy221/secret_scan/health PASS",
        "targeted": "17implementation +10independent PG activation probes; independent source/candidate33checks",
        "frozen_source": "49 exact at new deployed review",
    },
    "supersedes": "evidence/arch-007/review/2026-11-02-final-task-independent-review.json final P1 continuity gap resolved by same-authority explicitly bounded continuous activation and independently reviewed new deployment",
    "limitations": [
        "ARCH008 not started, no complete qualified trading-day or naturally positive trade-to-review pipeline claimed.",
        "Simulation-only, AG2612 one-lot/risk1000/Dec1 existing scope unchanged; no real routing.",
        "No automatic renewal of roles or SQL authority; roles explicitly expire at existing Dec1 cutoff, no daily manual renewal introduced.",
        "G10 natural traces prove new deployed process availability only; their old pin cannot execute at current generation11. Separate g11postresumeACCOUNT proof retained.",
        "Instantaneous heartbeat/Q4 readiness is short-lived; owner reenforces current facts each admission.",
        "Automatic backtesting not newly established by007; no unsupported unattended backtest claim.",
    ],
}
files = [
    B / "independent-current-11.json",
    B / "independent-immediate-11-resumed.json",
    B / "independent-original-reports-economics-copy-readonly.json",
    B / "independent-original-work-receipts.json",
    R / "2026-11-02-continuous-activation-source-candidate-independent-review.json",
]
o["evidence_hashes"] = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
(B / "independent-final-task-review.json").write_text(json.dumps(o, indent=2, default=str) + "\n")
print(
    json.dumps(
        {
            "verdict": o["verdict"],
            "checks": checks,
            "g11postresume_runs": [str(p["workflow"]["run_id"]) for p in chains],
        },
        indent=2,
    )
)
assert all(checks.values())
