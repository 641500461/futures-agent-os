"""Attribute saved timer failures and replay bounded critical-path durations."""

import argparse
from collections import defaultdict
from datetime import datetime
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from statistics import median


def seconds(trace):
    return (datetime.fromisoformat(trace["finished_at"]) - datetime.fromisoformat(trace["started_at"])).total_seconds()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("frozen", "qualification_registry", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    archived = json.loads(args.frozen.read_text())
    registry = json.loads(args.qualification_registry.read_text())["profiles"]
    lengths = defaultdict(list)
    timer_cases = []
    for run in archived["runs"]:
        for receipt in run["traces"]:
            role, trace = receipt["task_key"], receipt["content"]
            if trace["status"] == "COMPLETED":
                lengths[role].append(seconds(trace))
            elif trace.get("failure_code") == "LocalProviderDeadlineExceeded":
                timer_cases.append(
                    {
                        "run_id": run["run_id"],
                        "instrument": run["instrument"],
                        "role": role,
                        "budget": trace["budget"]["wall_seconds"],
                        "elapsed_s": round(seconds(trace), 3),
                    }
                )
    fixed = {
        role: seconds(registry[role]["qualification"]) for role in ("pre_trade_critic", "portfolio", "risk_analyst")
    }
    fixed_total = sum(fixed.values())
    durations = list(product(*(lengths[role] for role in ("main_select", "strategy", "main_synthesize"))))

    def within(select, strategy, synthesize, graph, specialists, reserve=0):
        serial = strategy + fixed_total
        return serial <= min(specialists, graph - reserve - select) and select + serial + synthesize <= graph

    results = {
        "old_115_graph_65_specialists": sum(within(*times, 115, 65) for times in durations),
        "opt_in_165_graph_90_specialists_45_synthesis_reserve": sum(within(*times, 165, 90, 45) for times in durations),
    }
    output = {
        "status": "MEASURED_TIMER_FAILURES_AND_COUNTERFACTUAL_PATH_ONLY",
        "source_sha256": sha256(args.frozen.read_bytes()).hexdigest(),
        "qualification_registry_sha256": sha256(args.qualification_registry.read_bytes()).hexdigest(),
        "actual_local_timer_failures": timer_cases,
        "completed_archived_durations_seconds": {
            role: {
                "count": len(values),
                "minimum": round(min(values), 3),
                "median": round(median(values), 3),
                "maximum": round(max(values), 3),
            }
            for role, values in lengths.items()
        },
        "completed_synthetic_qualification_seconds": fixed,
        "median_chain_seconds_excluding_overhead": round(
            fixed_total + sum(median(lengths[role]) for role in ("main_select", "strategy", "main_synthesize")), 3
        ),
        "combinations_of_available_durations": len(durations),
        "combinations_fit": results,
        "limits": [
            "The archive has no natural CANDIDATE to assert an observed full-chain timeout.",
            "The one qualification duration for each downstream specialist is synthetic and could understate live time.",
            "Combinations mix archived runs and omit overhead. They are a resource comparison, not a probability of success.",
            "No lease, freshness, artifact expiry, full-plan or authority facts are assumed extended.",
        ],
    }
    args.output.write_text(json.dumps(output, indent=2) + "\n")


if __name__ == "__main__":
    main()
