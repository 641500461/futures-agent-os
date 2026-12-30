#!/usr/bin/env python3
"""Prepare an opt-in LH candidate without installing, activating or connecting to SQL.

The generated runtime retains installed authority and paths. Installation requires
canonical pause/stop, reviewed policy and source, mode/bundle transition and
registry activation. This command grants no strategy or execution authority.
"""

from __future__ import annotations
import argparse
from copy import deepcopy
import json
from pathlib import Path

from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry

BINDING = {
    "hypothesis_ref": "arch008:lh-structural-range-reversal-v1",
    "strategy_ref": "grok-bot-discretionary-v1",
    "strategy_version": "lh-structural-range-reversal-v1",
    "horizon": "intraday",
    "scope": {"instrument": "DCE.LH2701", "decision_scope": "main-lh-i-simulation"},
}
VERSION = "lh-structural-range-reversal/1"


def prepare(installed_runtime: Path, output_directory: Path, qualification_ref: str) -> dict[str, object]:
    cfg = json.loads(installed_runtime.read_text())
    if (
        cfg.get("real_routing_enabled") is not False
        or cfg.get("decision_scope") != BINDING["scope"]["decision_scope"]
        or cfg.get("strategy_ref") != BINDING["strategy_ref"]
        or set(cfg.get("instruments", [])) != {"DCE.LH2701", "DCE.I2701"}
    ):
        raise ValueError("EXACT_LH_I_SIMULATION_SCOPE_REQUIRED")
    if not qualification_ref.strip():
        raise ValueError("EXPLICIT_DATA_CONTRACT_REVIEW_REFERENCE_REQUIRED")
    sources = {"installed.json": installed_runtime}
    sources.update(
        {
            name: Path(cfg[key])
            for key, name in (
                ("execution_policy", "execution-policy.json"),
                ("expert_registry", "experts.json"),
                ("full_phase_registry", "full.json"),
            )
        }
    )
    outputs = {name: output_directory / name for name in (*sources, "candidate-summary.json")}
    if any(path.resolve() in {source.resolve() for source in sources.values()} for path in outputs.values()):
        raise ValueError("CANDIDATE_MUST_NOT_OVERWRITE_INSTALLED_FILES")
    if any(path.exists() for path in outputs.values()):
        raise ValueError("EMPTY_CANDIDATE_DESTINATION_REQUIRED")
    policy = json.loads(sources["execution-policy.json"].read_text())
    if "lh_deterministic_entry" in policy:
        raise ValueError("LH_ENTRY_ALREADY_CONFIGURED")
    matches = [
        c
        for c in policy["strategy_data_contracts"]
        if c["instrument"] == "DCE.LH2701"
        and c["decision_scope"] == cfg["decision_scope"]
        and c["strategy_ref"] == cfg["strategy_ref"]
    ]
    if len(matches) != 1:
        raise ValueError("EXACT_ORIGINAL_LH_DATA_CONTRACT_REQUIRED")
    contract = deepcopy(matches[0])
    contract.update({key: BINDING[key] for key in ("hypothesis_ref", "strategy_ref", "strategy_version", "horizon")})
    contract["qualification_ref"] = qualification_ref
    policy["strategy_data_contracts"].append(contract)
    policy["lh_deterministic_entry"] = {"version": VERSION, "research_binding": deepcopy(BINDING)}
    StrategyDataRegistry.from_policy(policy)
    registries = {}
    for name in ("experts.json", "full.json"):
        registry = json.loads(sources[name].read_text())
        registry.pop("activation", None)
        registries[name] = registry
    output_directory.mkdir(parents=True, exist_ok=True)

    def write(name, value):
        outputs[name].write_text(json.dumps(value, indent=2) + "\n")

    write("execution-policy.json", policy)
    for name, registry in registries.items():
        write(name, registry)
    bundle = runtime_versions(outputs["experts.json"], outputs["full.json"], outputs["execution-policy.json"])
    cfg.update(binding_version=cfg["binding_version"] + 1, qualified_run_versions=[bundle])
    cfg["config_version"] = digest({key: value for key, value in cfg.items() if key != "config_version"})
    write("installed.json", cfg)
    summary = {
        "state": "INACTIVE_CANDIDATE_NOT_APPROVED_FOR_INSTALL",
        "bundle": bundle,
        "config_version": cfg["config_version"],
        "binding_version": cfg["binding_version"],
        "research_binding": BINDING,
        "sql_writes": 0,
        "process_actions": 0,
        "model_calls": 0,
        "historical_strategy_replays": 0,
    }
    write("candidate-summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-runtime", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--qualification-ref", required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.installed_runtime, args.output_directory, args.qualification_ref)))


if __name__ == "__main__":
    main()
