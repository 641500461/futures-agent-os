"""Economic runtime identity of exact qualified research/full-plan contracts."""

from __future__ import annotations
import json
from pathlib import Path
from .arch_shadow import digest
from .arch_experts import ExpertProfile, KINDS, MAIN_ROLES
from .arch_full_phase import FullPhaseProfile, ROLES


def runtime_manifest(experts: Path, full: Path, policy: Path) -> dict[str, object]:
    maps = {}
    for name, path, profile_type in (("research", experts, ExpertProfile), ("full_plan", full, FullPhaseProfile)):
        entries = json.loads(path.read_text())["profiles"]
        values = {}
        for role, entry in entries.items():
            profile = profile_type(**entry["config"])
            if profile.role != role:
                raise ValueError("PROFILE_ROLE_MAPPING_MISMATCH")
            payload = profile.payload()
            q = entry["qualification"]
            if q.get("status") != "COMPLETED" or q["profile_sha256"] != digest(payload):
                raise ValueError("EXACT_CURRENT_RUNTIME_QUALIFICATION_REQUIRED")
            values[role] = q["profile_sha256"]
        if (name == "research" and set(values) != set(KINDS) | MAIN_ROLES) or (
            name == "full_plan" and set(values) != set(ROLES)
        ):
            raise ValueError("REQUIRED_RUNTIME_ROLES_MISSING")
        maps[name] = values
    return {
        "schema_version": "arch007-runtime-versions/1",
        "profiles": maps,
        "execution_policy_sha256": digest(json.loads(policy.read_text())),
        "full_phase_versions_hash": digest(maps["full_plan"]),
    }


def runtime_versions(experts: Path, full: Path, policy: Path) -> str:
    return digest(runtime_manifest(experts, full, policy))
