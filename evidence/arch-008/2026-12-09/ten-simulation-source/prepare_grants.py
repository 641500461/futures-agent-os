"""Prepare file-only local simulation grants; never install or activate them."""

from argparse import ArgumentParser
from copy import deepcopy
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path

VARIETIES = ("SHFE.AU", "SHFE.CU", "SHFE.FU", "DCE.PP", "DCE.M", "DCE.Y", "DCE.C", "CZCE.CF")
USES = ["RESEARCH", "SIMULATION_DECISION", "SIMULATION_EXECUTION", "LOCAL_RAW_RETENTION"]
OPEN_CUTOFF = "2026-12-11T00:00:00+08:00"


def prepare(baseline_path: Path, directory: Path, recorded_at: str) -> dict:
    baseline = json.loads(baseline_path.read_text())
    assert len(baseline["grants"]) == 1
    pair = baseline["grants"][0]
    assert pair["source_ref"] == "tqsdk:quote:v1"
    assert set(pair["varieties"]) == {"DCE.LH", "DCE.I"}
    assert pair["allowed_uses"] == USES
    assert pair["environment"] == "LOCAL_ONLY" and pair["redistribution_allowed"] is False
    assert pair["effective_until"] == "2026-12-11T01:41:09.486058+00:00"
    assert datetime.fromisoformat(recorded_at).utcoffset() is not None
    evidence = {
        "status": "TRUSTED_OPERATOR_LOCAL_SIMULATION_SOURCE_USE_REVIEW",
        "task": "ARCH-008",
        "recorded_at": recorded_at,
        "reviewer_identity": "/root/lh_review",
        "requested_model": "GPT-6.1 Sol",
        "requested_reasoning_effort": "medium",
        "actual_model": "NOT_EXPOSED",
        "actual_reasoning_effort": "NOT_EXPOSED",
        "operator_authorization": "Current user explicitly authorized all ten selected varieties for canonical local simulated trading; coordinator confirmed existing pair source cutoff for protection and unchanged new-open cutoff.",
        "public_sources": [
            {
                "url": "https://www.shinnytech.com/products/tqsdk",
                "checked_on": "2026-12-09",
                "support": "Authenticated users may use machine-readable quotes in their own programs; onward resale or redistribution of quotes is prohibited. Product description includes simulation.",
            },
            {
                "url": "https://doc.shinnytech.com/tqsdk/latest/reference/tqsdk.sim.html",
                "checked_on": "2026-12-09",
                "support": "Official TqSim documentation describes local account matching and configurable simulated commission and margin.",
            },
            {
                "url": "https://doc.shinnytech.com/tqsdk/latest/usage/trade.html",
                "checked_on": "2026-12-09",
                "support": "Official account documentation distinguishes local TqSim from provider or real accounts.",
            },
        ],
        "scope": {
            "source_ref": "tqsdk:quote:v1",
            "new_varieties": list(VARIETIES),
            "allowed_uses": USES,
            "environment": "LOCAL_ONLY",
            "redistribution_allowed": False,
        },
        "retention_interpretation": "Limited selected decision/order/fill/protection audit facts retained privately by the same local program are reviewed as own-program use, following the existing 2026-11-11 pair policy. This is the operator's documented interpretation, not a separate vendor retention licence or entitlement grant.",
        "retention_boundary": "Current quotes in RAM; persist only selected decision and simulation audit evidence required by existing canonical owners. No bulk raw archive or external quote reporting authorised here.",
        "new_open_authority_cutoff": OPEN_CUTOFF,
        "source_effective_until": pair["effective_until"],
        "cutoff_distinction": "Source-use validity matches the existing pair protection window through 2026-12-11 09:41:09.486058 Asia/Shanghai. New opening authority still ends at 00:00; valid source data after that point supports existing-position protection and accounting only. Source grants themselves do not grant order authority.",
        "model_and_notification_egress": "New eight-variety model inputs contain compact derived features and self-authored candidate/plan facts, excluding raw quote rows or replayable source time series. Notifications contain own simulation decisions/orders/fills/PnL, not vendor quote payloads.",
        "egress_evidence_limit": "The public page explicitly prohibits quote redistribution but does not define whether a private cloud model processor is redistribution. Derived-only egress is the selected implementation to avoid that ambiguity, not a claimed additional vendor prohibition.",
        "not_authority": [
            "No exchange rule or fee qualification",
            "No mandate, strategy, profile activation or producer generation change",
            "No real-money trading or real order routing",
            "No source access after the stated cutoff",
        ],
        "preserved_pair_grant_sha256": hashlib.sha256(
            json.dumps(pair, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        "precedent": "evidence/maint-003/2026-11-11/pilot-local-use.json",
    }
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "source-use-review.json"
    path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n")
    evidence_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    candidate = deepcopy(baseline)
    for variety in VARIETIES:
        candidate["grants"].append(
            {
                "source_ref": "tqsdk:quote:v1",
                "varieties": [variety],
                "allowed_uses": list(USES),
                "environment": "LOCAL_ONLY",
                "redistribution_allowed": False,
                "recorded_at": recorded_at,
                "effective_until": pair["effective_until"],
                "evidence_ref": "evidence://arch-008/2026-12-09/ten-simulation-source/source-use-review",
                "evidence_sha256": evidence_hash,
            }
        )
    assert candidate["grants"][0] == pair
    (directory / "merged-grant-candidate.json").write_text(json.dumps(candidate, indent=2) + "\n")
    return candidate


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-grant", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--recorded-at", default=datetime.now(UTC).isoformat())
    args = parser.parse_args()
    prepare(args.baseline_grant, args.output_directory, args.recorded_at)
