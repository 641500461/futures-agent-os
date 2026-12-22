"""Offline preservation of all 14 existing qualified profiles/receipts."""

import argparse
import json
from pathlib import Path
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, invoke as full_invoke
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.agent_orchestration.arch_shadow import digest

HERE = Path(__file__).resolve().parent


def check(experts, full, policy):
    replay = []
    for filename, typ, fn in [(experts, ExpertProfile, invoke), (full, FullPhaseProfile, full_invoke)]:
        value = json.loads(Path(filename).read_text())
        baseline = json.loads(
            (HERE / ("baseline-experts.json" if typ is ExpertProfile else "baseline-full.json")).read_text()
        )
        if value["profiles"] != baseline["profiles"]:
            raise ValueError("ALL_PROFILES_AND_REAL_RECEIPTS_MUST_REMAIN_EXACT")
        for role, entry in value["profiles"].items():
            q = entry["qualification"]
            profile = typ(**entry["config"])
            if profile.payload() != q["profile"] or digest(profile.payload()) != q["profile_sha256"]:
                raise ValueError("EXACT_PROFILE_REQUIRED")
            result = fn(profile, q["input"], lambda request: dict(q["provider_receipt"]))
            if result["status"] != "COMPLETED" or result["output"] != q["output"]:
                raise ValueError("PASSIVE_REPLAY_FAILED")
            replay.append(role)
    if len(replay) != 14 or json.loads(Path(policy).read_text()) != json.loads(
        (HERE / "baseline-policy.json").read_text()
    ):
        raise ValueError("ORIGINAL_ROLES_AND_EXECUTION_POLICY_REQUIRED")
    return {
        "status": "PASS_EXISTING_QUALIFICATION_REPLAY_ONLY",
        "bundle": runtime_versions(Path(experts), Path(full), Path(policy)),
        "roles": replay,
        "provider_calls": 0,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--experts", required=True)
    p.add_argument("--full", required=True)
    p.add_argument("--policy", required=True)
    a = p.parse_args()
    print(json.dumps(check(a.experts, a.full, a.policy), indent=2))
