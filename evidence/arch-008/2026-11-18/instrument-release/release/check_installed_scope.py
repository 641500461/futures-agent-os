"""Explicit installed scope qualification compatibility; no models or business writes."""

import argparse
from datetime import UTC, datetime
import json
from pathlib import Path
from sqlalchemy import create_engine, text
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile, invoke as full_invoke
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.agent_orchestration.arch_shadow import digest


def check(config_path, database_url):
    config = json.loads(Path(config_path).read_text())
    if config["real_routing_enabled"] is not False:
        raise ValueError("SIMULATION_ONLY_REQUIRED")
    bundle = runtime_versions(
        Path(config["expert_registry"]), Path(config["full_phase_registry"]), Path(config["execution_policy"])
    )
    if config["qualified_run_versions"] != [bundle]:
        raise ValueError("INSTALLED_BUNDLE_CHANGED")
    roles = []
    for key, typ, fn in [
        ("expert_registry", ExpertProfile, invoke),
        ("full_phase_registry", FullPhaseProfile, full_invoke),
    ]:
        registry = json.loads(Path(config[key]).read_text())
        for role, entry in registry["profiles"].items():
            q = entry["qualification"]
            profile = typ(**entry["config"])
            if profile.payload() != q["profile"] or digest(profile.payload()) != q["profile_sha256"]:
                raise ValueError("INSTALLED_PROFILE_CHANGED")
            result = fn(profile, q["input"], lambda request: dict(q["provider_receipt"]))
            if result["status"] != "COMPLETED" or result["output"] != q["output"]:
                raise ValueError("EXISTING_RECEIPT_REPLAY_FAILED")
            roles.append(role)
    if len(roles) != 14:
        raise ValueError("FOURTEEN_ROLES_REQUIRED")
    with create_engine(database_url, hide_parameters=True).connect() as c, c.begin():
        c.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        row = (
            c.execute(
                text(
                    "SELECT producer_id,generation,state,config_version FROM fao.arch_producer_binding WHERE account_id=:account AND decision_scope=:scope"
                ),
                {
                    "account": config["account_id"].removeprefix("simulation_account_"),
                    "scope": config["decision_scope"],
                },
            )
            .mappings()
            .one()
        )
        if (
            row["config_version"] != config["config_version"]
            or row["producer_id"] != "internal-main"
            or row["state"] != "ACTIVE"
        ):
            raise ValueError("CURRENT_PRODUCER_CHANGED")
        control = dict(
            c.execute(
                text(
                    "SELECT paused,stop_token IS NOT NULL fenced,request_id FROM fao.grok_operator_control WHERE singleton"
                )
            )
            .mappings()
            .one()
        )
    return {
        "status": "PASS_PASSIVE_COMPATIBILITY_ONLY",
        "recorded_at": datetime.now(UTC).isoformat(),
        "config": str(config_path),
        "scope": config["decision_scope"],
        "bundle": bundle,
        "producer": dict(row),
        "control": control,
        "roles": roles,
        "provider_calls": 0,
        "production_writes": 0,
        "execution_readiness": "NOT_CERTIFIED_BY_THIS_CHECK",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--config", type=Path, required=True)
    p.add_argument("--database-url", required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    a.output.write_text(json.dumps(check(a.config, a.database_url), indent=2) + "\n")
