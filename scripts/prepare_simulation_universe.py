"""Prepare an inactive ten-contract simulation bundle from the reviewed watchlist."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from futures_agent_os.adapters.research_market_monitor import monitor_allocations
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.research_model_view import TEN_SIMULATION_POLICY_SCOPE
from futures_agent_os.agent_orchestration.runtime_versions import runtime_versions
from futures_agent_os.agent_orchestration.strategy_data_requirements import StrategyDataRegistry


def read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def prepare(installed: Path, watchlist: Path, out: Path, *, qualification_ref: str) -> dict[str, Any]:
    config = read(installed)
    if (
        config.get("schema_version") != "arch007-installed-runtime/2"
        or config.get("real_routing_enabled") is not False
        or config.get("decision_scope") != "main-lh-i-simulation"
        or config.get("strategy_ref") != "grok-bot-discretionary-v1"
        or set(config.get("instruments", [])) != {"DCE.LH2701", "DCE.I2701"}
        or not qualification_ref.strip()
    ):
        raise ValueError("EXACT_SIMULATION_BASE_AND_REVIEW_REFERENCE_REQUIRED")
    additions = sorted(monitor_allocations(read(watchlist)).values())
    policy = read(Path(config["execution_policy"]))
    if policy.get("scope") != "LH2701_I2701_LOCAL_SIMULATION_ONLY":
        raise ValueError("EXACT_EXISTING_EXECUTION_POLICY_REQUIRED")
    base = [
        item
        for item in policy["strategy_data_contracts"]
        if item["instrument"] == "DCE.I2701"
        and item["decision_scope"] == config["decision_scope"]
        and item["strategy_ref"] == config["strategy_ref"]
    ]
    if len(base) != 1:
        raise ValueError("EXACT_QUOTE_DATA_TEMPLATE_REQUIRED")
    template = deepcopy(base[0])
    template.update(
        strategy_version="intraday-direct-quote-discretionary-v1",
        hypothesis_ref="arch008:direct-quote-discretionary-v1",
        qualification_ref=qualification_ref,
    )
    policy["strategy_data_contracts"].extend({**template, "instrument": instrument} for instrument in additions)
    policy.update(scope=TEN_SIMULATION_POLICY_SCOPE, direct_strategy_instruments=additions)
    contracts = StrategyDataRegistry.from_policy(policy).contracts
    if {item.instrument for item in contracts} != set(config["instruments"]) | set(additions):
        raise ValueError("EXACT_TEN_STRATEGY_DATA_CONTRACTS_REQUIRED")
    # All output paths are new and registries are copied without active bindings.
    out.mkdir(parents=True, exist_ok=False)
    paths = {
        k: out / n
        for k, n in (
            ("execution_policy", "execution-policy.json"),
            ("expert_registry", "experts.json"),
            ("full_phase_registry", "full.json"),
        )
    }
    for key in ("expert_registry", "full_phase_registry"):
        registry = read(Path(config[key]))
        registry.pop("activation", None)
        paths[key].write_text(json.dumps(registry, indent=2) + "\n")
    paths["execution_policy"].write_text(json.dumps(policy, indent=2) + "\n")
    bundle = runtime_versions(paths["expert_registry"], paths["full_phase_registry"], paths["execution_policy"])
    config.update(
        instruments=[*config["instruments"], *additions],
        mandate_version=config["mandate_version"] + 1,
        binding_version=config["binding_version"] + 1,
        qualified_run_versions=[bundle],
        opening_schedule_delay_seconds=90,
        retry_small_future_quotes=True,
        new_open_watch_window="BEIJING_0900_2300",
    )
    config["config_version"] = digest({k: v for k, v in config.items() if k != "config_version"})
    (out / "installed.json").write_text(json.dumps(config, indent=2) + "\n")
    return config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed-runtime", type=Path, required=True)
    parser.add_argument("--watchlist", type=Path, required=True)
    parser.add_argument("--output-directory", type=Path, required=True)
    parser.add_argument("--qualification-ref", required=True)
    args = parser.parse_args()
    config = prepare(
        args.installed_runtime, args.watchlist, args.output_directory, qualification_ref=args.qualification_ref
    )
    print(
        json.dumps(
            {
                "status": "INACTIVE_CANDIDATE",
                "instruments": config["instruments"],
                "bundle": config["qualified_run_versions"][0],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
