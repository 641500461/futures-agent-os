"""Offline-only exact 13-peer preservation and 14 receipt replay; no provider calls."""

import argparse
import json
from pathlib import Path
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, invoke as full_invoke
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions

HERE = Path(__file__).resolve().parent


def read(p):
    return json.loads(Path(p).read_text())


def require(v, code):
    if not v:
        raise ValueError(code)


def check(experts, full, policy):
    old = read(HERE / "baseline-experts.json")
    new = read(experts)
    require(new["profiles"].keys() == old["profiles"].keys(), "ROLES_CHANGED")
    require(read(full)["profiles"] == read(HERE / "baseline-full.json")["profiles"], "FULL_FIVE_CHANGED")
    require(read(policy) == read(HERE / "baseline-policy.json"), "EXECUTION_POLICY_CHANGED")
    for role, entry in old["profiles"].items():
        if role != "main_synthesize":
            require(new["profiles"][role] == entry, "PEER_PROFILE_OR_RECEIPT_CHANGED")
    before = old["profiles"]["main_synthesize"]
    after = new["profiles"]["main_synthesize"]
    require(after["config"] == {**before["config"], "max_tokens": 50000}, "ONLY_SYNTHESIS_MAX_TOKENS_MAY_CHANGE")
    q = after["qualification"]
    oq = before["qualification"]
    require(q["provider_receipt"] != oq["provider_receipt"], "OLD_RECEIPT_REUSED")
    require(q["profile_sha256"] != oq["profile_sha256"], "NEW_POLICY_IDENTITY_REQUIRED")
    for key in ["prompt_sha256", "schema_sha256", "toolset_sha256", "provider_environment"]:
        require(q["profile"][key] == oq["profile"][key], "PROMPT_SCHEMA_TOOLS_ENV_CHANGED")
    replays = []
    for registry, typ, fn in [(new, ExpertProfile, invoke), (read(full), FullPhaseProfile, full_invoke)]:
        for role, entry in registry["profiles"].items():
            qual = entry["qualification"]
            profile = typ(**entry["config"])
            require(
                profile.payload() == qual["profile"] and digest(profile.payload()) == qual["profile_sha256"],
                "EXACT_PROFILE_REQUIRED",
            )
            require(digest(qual["input"]) == qual["input_sha256"], "INPUT_DIGEST_CHANGED")
            result = fn(profile, qual["input"], lambda request: dict(qual["provider_receipt"]))
            require(result["status"] == "COMPLETED" and result["output"] == qual["output"], "PASSIVE_REPLAY_FAILED")
            replays.append({"role": role, "profile_sha256": qual["profile_sha256"]})
    require(len(replays) == 14, "FOURTEEN_ROLES_REQUIRED")
    return {
        "status": "OFFLINE_PASS_NOT_ACTIVATED",
        "bundle": runtime_versions(Path(experts), Path(full), Path(policy)),
        "replays": replays,
        "provider_calls": 0,
        "production_writes": 0,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--experts", required=True)
    p.add_argument("--full", required=True)
    p.add_argument("--policy", required=True)
    a = p.parse_args()
    print(json.dumps(check(a.experts, a.full, a.policy), indent=2))
