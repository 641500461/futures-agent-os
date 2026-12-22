"""Replay frozen real receipts locally; this does not make provider calls."""

import json
from pathlib import Path

from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest

ROOT = Path(__file__).resolve().parents[3]
source = ROOT / "evidence/arch-005/2026-10-30/provider-learning-consumption.json"
report = json.loads(source.read_text())
checks = {}
for role, row in report["roles"].items():
    for name, trace in {"qualification": row["qualification"], **row["cases"]}.items():
        profile = ExpertProfile(**trace["profile"]["config"])
        replay = invoke(
            profile,
            trace["input"],
            lambda request, receipt=trace["provider_receipt"]: receipt,
            profile_payload=trace["profile"],
        )
        checks[role + ":" + name] = {
            "status": replay["status"],
            "same_output": replay.get("output") == trace.get("output"),
            "input_digest_ok": digest(trace["input"]) == trace["input_sha256"],
            "same_profile_as_qualification": trace["profile_sha256"] == row["qualification"]["profile_sha256"],
        }
chain = json.loads(Path(report["source_chain_path"]).read_text())
out = {
    "source_chain_digest_ok": digest(chain) == report["source_chain_sha256"],
    "receipt_replays": checks,
    "all_pass": all(
        all(value is True or value == "COMPLETED" for value in check.values()) for check in checks.values()
    ),
}
assert out["source_chain_digest_ok"] and out["all_pass"]
(Path(__file__).parent / "provider-receipt-audit.json").write_text(json.dumps(out, indent=2) + "\n")
print("PASS: source chain and eight frozen real receipts replay identically")
