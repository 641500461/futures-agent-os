"""Audit explicit candidate scope and passively replay new research qualification."""

from pathlib import Path
import json
import hashlib
from datetime import datetime, UTC
from futures_agent_os.agent_orchestration.research_refresh import InstalledRefreshPorts

root = Path("/Users/qiu/work/futures-agent-os")
cand = root / ".runtime/arch008-instrument-config-candidate"
private = cand / ".runtime/refresh-qualification"


def read(p):
    return json.loads(Path(p).read_text())


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


old_path = root / ".runtime/arch008-research-inputs/provider-environment-v4/research-config.json"
old = read(old_path)
old_act_path = Path(old["activation_file"])
old_act = read(old_act_path)
config_path = private / "candidate-config.json"
config = read(config_path)
act_path = private / "candidate-activation.json"
act = read(act_path)
receipt_path = private / "qualification.json"
record = read(receipt_path)
for field in ["account_id", "instrument", "strategy_ref", "decision_scope"]:
    assert config[field] == act[field] == old_act[field]
for field in ["active_until", "scope", "policy_revision_reviewed", "criterion_policy"]:
    assert act[field] == old_act[field]
assert datetime.fromisoformat(old_act["active_from"]) <= datetime.fromisoformat(act["active_from"]) <= datetime.now(UTC)
assert act["qualification_ref"] == str(receipt_path) and act["qualification_sha256"] == sha(receipt_path)
assert act["no_runtime_activation_yet"] is True
adapter = InstalledRefreshPorts(None, config)
identity = adapter.qualification(datetime.now(UTC))
assert identity == record["qualification"]["profile_sha256"] == act["profile_sha256"]
assert record["publication_allowed"] is False and record["scope"] == "SYNTHETIC_QUALIFICATION_ONLY"
observed = record["qualification"]["observation"]["model_observation"]
assert observed["usage"]["totalTokens"] == 8138
assert observed["model"] == "gpt-6.1-sol" and observed["reasoning_effort"] == "low"
assert record["qualification"]["model_called"] is True
old_current_keys = {
    k: old[k]
    for k in [
        "account_id",
        "enabled",
        "real_routing_enabled",
        "schema_version",
        "max_input_bytes",
        "validation_config",
        "cost_assumption_ref",
        "forbidden_content_hashes",
    ]
}
assert {k: config[k] for k in old_current_keys} == old_current_keys
result = {
    "status": "PASS_SCOPE_COPY_AND_EXACT_PASSIVE_QUALIFICATION",
    "old_config_path": str(old_path),
    "old_config_sha256": sha(old_path),
    "old_activation_path": str(old_act_path),
    "old_activation_sha256": sha(old_act_path),
    "candidate_config_sha256": sha(config_path),
    "candidate_activation_sha256": sha(act_path),
    "candidate_qualification_sha256": sha(receipt_path),
    "new_profile_sha256": identity,
    "scope": {
        k: act[k]
        for k in ["account_id", "instrument", "strategy_ref", "decision_scope", "active_from", "active_until", "scope"]
    },
    "total_tokens": 8138,
    "model": observed["model"],
    "effort": observed["reasoning_effort"],
    "new_provider_calls": 0,
    "production_writes": 0,
    "runtime_activation": False,
    "limits": [
        "Existing legacy config lacks3 scope keys; explicit candidate adds them from original separately approved activation, no invented defaults.",
        "Old source-qualified job does not become newly activated by this isolated evidence; shared-tree release/config/qualification needs coordinated cutover.",
    ],
}
p = root / "evidence/arch-008/2026-11-18/instrument-config/independent-review/qualification-probes.json"
p.write_text(json.dumps(result, indent=2) + "\n")
print(p)
