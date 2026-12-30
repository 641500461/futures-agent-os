"""Read-only candidate qualification and compatibility checks; no model/DB calls."""

import json
from pathlib import Path
from futures_agent_os.agent_orchestration import arch_experts as ex, arch_full_phase as full
from futures_agent_os.agent_orchestration.runtime_versions import runtime_manifest

root = Path.cwd()


def read(path):
    return json.loads(Path(path).read_text())


installed = read(root / ".runtime/maint004/installed.json")
old = read(installed["expert_registry"])
new = read(root / ".runtime/arch008-synth50-candidate/qualification/experts.json")
fullreg = read(installed["full_phase_registry"])
unchanged = []
replays = []
for kind, before, after, cls in [
    ("expert", old, new, ex.ExpertProfile),
    ("full_plan", fullreg, fullreg, full.FullPhaseProfile),
]:
    for role, entry in after["profiles"].items():
        p = cls(**entry["config"])
        identity = p.payload()
        receipt = entry["qualification"]
        assert receipt["profile_sha256"] == ex.digest(identity)
        replay = (
            ex.invoke(p, receipt["input"], lambda _: receipt["provider_receipt"], profile_payload=identity)
            if kind == "expert"
            else full.invoke(p, receipt["input"], lambda _: receipt["provider_receipt"])
        )
        assert replay["status"] == "COMPLETED", (kind, role, replay.get("failure_code"))
        replays.append(f"{kind}:{role}")
        if role != "main_synthesize":
            assert entry == before["profiles"][role]
            assert p.max_tokens == 32000
            unchanged.append(f"{kind}:{role}")
assert len(unchanged) == 13 and len(replays) == 14
entry = new["profiles"]["main_synthesize"]
assert {k: v for k, v in entry["config"].items() if k != "max_tokens"} == {
    k: v for k, v in old["profiles"]["main_synthesize"]["config"].items() if k != "max_tokens"
}
assert entry["config"]["max_tokens"] == 50000
oldpayload = ex.ExpertProfile(**old["profiles"]["main_synthesize"]["config"]).payload()
newpayload = ex.ExpertProfile(**entry["config"]).payload()
assert {k: v for k, v in oldpayload.items() if k not in ["config", "model_budget_policy"]} == {
    k: v for k, v in newpayload.items() if k not in ["config", "model_budget_policy"]
}
manifest = runtime_manifest(
    root / ".runtime/arch008-synth50-candidate/qualification/experts.json",
    Path(installed["full_phase_registry"]),
    Path(installed["execution_policy"]),
)
base = runtime_manifest(
    Path(installed["expert_registry"]), Path(installed["full_phase_registry"]), Path(installed["execution_policy"])
)
assert [
    k for k in base["profiles"]["research"] if base["profiles"]["research"][k] != manifest["profiles"]["research"][k]
] == ["main_synthesize"]
assert base["profiles"]["full_plan"] == manifest["profiles"]["full_plan"]
assert base["execution_policy_sha256"] == manifest["execution_policy_sha256"]
receipt = entry["qualification"]
summary = read(root / "evidence/arch-008/2026-11-18/synth50/qualification-summary.json")
assert ex.digest(receipt) == summary["receipt_sha256"]
assert receipt["provider_receipt"]["usage"]["totalTokens"] == 33314
assert receipt["output"]["decision"] == "DEFER"
assert receipt["input"]["snapshot"]["purpose"] == "RESEARCH"
assert receipt["profile"]["config"]["effort"] == "low"
assert receipt["budget"]["tokens"] == 50000
assert ex.digest(newpayload) != ex.digest(oldpayload)
changes = []
for path in (root / "src").rglob("*.py"):
    candidate = root / ".runtime/arch008-synth50-candidate" / path.relative_to(root)
    if candidate.read_bytes() != path.read_bytes():
        changes.append(str(path.relative_to(root)))
assert sorted(changes) == [
    "src/futures_agent_os/agent_orchestration/arch_experts.py",
    "src/futures_agent_os/agent_orchestration/arch_model_budget.py",
]
print(
    json.dumps(
        {
            "unchanged_profiles": unchanged,
            "passed_receipt_replays": replays,
            "changed_source": changes,
            "new_profile_sha256": ex.digest(newpayload),
            "candidate_manifest_sha256": ex.digest(manifest),
            "qualification_total_tokens": 33314,
            "qualification_decision": "DEFER",
        },
        indent=2,
    )
)
