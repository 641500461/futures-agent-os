"""Offline, no model/SQL/service writes. Run with reviewed candidate src on PYTHONPATH.

A PASS permits review of a candidate only; it is not activation or live readiness.
"""

from __future__ import annotations
import argparse
import json
import hashlib
import futures_agent_os.agent_orchestration.arch_experts as expert_module
from pathlib import Path
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke as expert_invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, invoke as full_invoke
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions

HERE = Path(__file__).resolve().parent
NEW_PROFILE = "bf40e89beefbbcb08350363e6aeb8ae26a71f1014167695a4db2bf6919bd4dfd"
NEW_BUNDLE = "58743a60d6d1cecce2ab26588c683c1dd0df014939679d83dfe5d8cea4474819"


def require(value, code):
    if not value:
        raise ValueError(code)


def read(path):
    return json.loads(Path(path).read_text())


def check(experts, full, policy):
    old_experts, old_full = read(HERE / "baseline-experts.json"), read(HERE / "baseline-full.json")
    new_experts, new_full = read(experts), read(full)
    require(set(new_experts["profiles"]) == set(old_experts["profiles"]), "EXPERT_ROLES_CHANGED")
    require(new_full["profiles"] == old_full["profiles"], "FIVE_FULL_PROFILES_OR_RECEIPTS_CHANGED")
    require(read(policy) == read(HERE / "baseline-policy.json"), "EXECUTION_POLICY_CHANGED")
    for role, old in old_experts["profiles"].items():
        if role != "strategy":
            require(new_experts["profiles"][role] == old, "OTHER_EIGHT_PROFILES_OR_RECEIPTS_CHANGED")
    strategy = new_experts["profiles"]["strategy"]
    old = old_experts["profiles"]["strategy"]
    require(strategy["config"] == {**old["config"], "revision": 7}, "STRATEGY_CONFIG_NOT_EXACT_R7")
    q = strategy.get("qualification", {})
    require(
        q.get("status") == "COMPLETED" and q.get("profile_sha256") == NEW_PROFILE,
        "NEW_STRATEGY_REAL_QUALIFICATION_REQUIRED",
    )
    require(
        q.get("input") == old["qualification"]["input"]
        and q.get("input_sha256") == old["qualification"]["input_sha256"],
        "FROZEN_INPUT_CHANGED",
    )
    require(q.get("provider_receipt") != old["qualification"]["provider_receipt"], "OLD_STRATEGY_RECEIPT_REUSED")
    require(
        hashlib.sha256(Path(expert_module.__file__).read_bytes()).hexdigest()
        == "dbfc6ed5ea99a9c13148b882f9f22145dcaf9d1f3f11e02945ab6adec8deaaf2",
        "REVIEWED_CANDIDATE_SOURCE_REQUIRED",
    )
    replays = []
    for kind, registry, typ, invoke in [
        ("expert", new_experts, ExpertProfile, expert_invoke),
        ("full_phase", new_full, FullPhaseProfile, full_invoke),
    ]:
        for role, entry in registry["profiles"].items():
            qual = entry["qualification"]
            require(digest(qual["input"]) == qual["input_sha256"], "INPUT_DIGEST_CHANGED")
            profile = typ(**entry["config"])
            require(
                qual["profile"] == profile.payload() and qual["profile_sha256"] == digest(profile.payload()),
                "EXACT_CURRENT_PROFILE_REQUIRED",
            )

            def receipt(request):
                return dict(qual["provider_receipt"])

            replay = invoke(profile, qual["input"], receipt)
            require(replay["status"] == "COMPLETED" and replay["output"] == qual["output"], "PASSIVE_REPLAY_FAILED")
            replays.append(
                {"kind": kind, "role": role, "profile_sha256": qual["profile_sha256"], "status": "COMPLETED"}
            )
    bundle = runtime_versions(Path(experts), Path(full), Path(policy))
    require(len(replays) == 14 and bundle == NEW_BUNDLE, "NEW_EXACT_14_ROLE_BUNDLE_REQUIRED")
    return {
        "status": "OFFLINE_CANDIDATE_PASS_NOT_ACTIVATED",
        "bundle": bundle,
        "replays": replays,
        "real_provider_calls": 0,
        "production_writes": 0,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--experts", type=Path, required=True)
    p.add_argument("--full", type=Path, required=True)
    p.add_argument("--policy", type=Path, required=True)
    a = p.parse_args()
    print(json.dumps(check(a.experts, a.full, a.policy), indent=2))


if __name__ == "__main__":
    main()
