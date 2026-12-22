"""Summarize private candidate receipts without exposing research payloads or credentials."""

from datetime import UTC, datetime
import json
import re
from pathlib import Path

from futures_agent_os.agent_orchestration.arch_shadow import digest

BASE = Path(".runtime/arch008-repair")
result = {
    "task": "ARCH-008",
    "record_type": "TECHNICAL_REPAIR_CANDIDATE_QUALIFICATIONS",
    "observed_at": datetime.now(UTC).isoformat(),
    "production_writes": False,
    "production_activation": False,
    "overall_acceptance": "PENDING",
    "implementation": {
        "assigned_model": "GPT-6.1 Sol",
        "assigned_reasoning_effort": "medium",
        "actual_provider_metadata": "NOT_EXPOSED",
        "identity": "/root/arch008_repair",
    },
    "role_receipts": [],
    "prior_failed_attempts": [],
}
for kind in ["expert", "full-phase"]:
    file = BASE / f"{kind}-profiles.json"
    if not file.exists():
        continue
    root = json.loads(file.read_text())
    for role, entry in root["profiles"].items():
        q = entry["qualification"]
        receipt = q.get("provider_receipt", {})
        result["role_receipts"].append(
            {
                "kind": kind,
                "role": role,
                "status": q["status"],
                "failure_code": q.get("failure_code"),
                "revision": entry["config"]["revision"],
                "profile_sha256": q["profile_sha256"],
                "input_sha256": q["input_sha256"],
                "output_sha256": digest(q.get("output")),
                "started_at": q["started_at"],
                "finished_at": q["finished_at"],
                "model": receipt.get("model"),
                "reasoning_effort": receipt.get("reasoning_effort"),
                "provider_status": receipt.get("status"),
                "provider_response_observed": receipt.get("provider_response_observed"),
                "timeout_seconds": entry["config"]["timeout_seconds"],
                "max_tokens": entry["config"]["max_tokens"],
                "usage": receipt.get("usage"),
                "runner_identity": {key: value for key, value in q["profile"].items() if key.startswith("runner_")},
            }
        )
    previous = BASE / "qualification-attempt-1" / f"{kind}-profiles.json"
    if previous.exists():
        for role, entry in json.loads(previous.read_text())["profiles"].items():
            q = entry["qualification"]
            result["prior_failed_attempts"].append(
                {
                    "kind": kind,
                    "role": role,
                    "status": q["status"],
                    "failure_code": q.get("failure_code"),
                    "started_at": q["started_at"],
                    "finished_at": q["finished_at"],
                    "provider_receipt_present": "provider_receipt" in q,
                }
            )
result["all_fourteen_completed"] = len(result["role_receipts"]) == 14 and all(
    x["status"] == "COMPLETED" for x in result["role_receipts"]
)
# Preserve complete audit values locally; public evidence uses readable digest prefixes.
private_raw = Path(".runtime/arch008-repair/qualifications-raw.json")
private_raw.write_text(json.dumps(result, indent=2, default=str) + "\n")
result = json.loads(
    re.sub(
        r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])",
        lambda match: match.group(0)[:7] + "…",
        json.dumps(result, default=str),
    )
)
result["public_digest_format"] = "Seven hexadecimal characters plus ellipsis; complete values in private raw evidence."
result["exact_private_record"] = str(private_raw)
result["exact_runner_lookup"] = ".runtime/arch008-repair/pinned-runner.json"
print(json.dumps(result, indent=2))
