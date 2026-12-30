"""Reconcile fixed L1 paths and archived Strategy examples at two cost levels."""

import argparse
from collections import defaultdict
import csv
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

from futures_agent_os.execution_simulation.fill_model import L1FillModel


D = Decimal
EXAMPLES = {
    "105f9cff-6fbd-5dd8-947d-ec32967b36bb": ("SHORT", "9955", "Earlier trade low, no cover ask implied"),
    "6ac7c87f-a888-5b38-b5a6-f18f3e72d656": ("LONG", "9965", "Prior observed bid, not shown as repeatable exit"),
    "fb51cc6a-197c-5310-b178-f1729a1c31cf": ("SHORT", "9840", "Earlier trade low, no cover ask implied"),
}


def read_book(path, needed):
    found = {}
    with path.open() as stream:
        for item in csv.DictReader(stream):
            ns = int(item["datetime"])
            if ns in needed:
                assert ns not in found
                found[ns] = {side: (D(item[side + "_price1"]), D(item[side + "_volume1"])) for side in ("bid", "ask")}
    assert set(found) == needed
    return found


def money(entry, exit_price, sign, multiplier, open_rate, close_rate):
    gross = sign * (exit_price - entry) * multiplier
    fee = (open_rate * entry + close_rate * exit_price) * multiplier
    return gross, fee, gross - fee


def direction(name):
    assert name in {"LONG", "SHORT"}
    return (1, "ask", "bid") if name == "LONG" else (-1, "bid", "ask")


def probe_rules(path):
    raw = json.loads(path.read_text())
    (rule,) = [rule for rule in raw["rules"] if rule["actual_contract"].upper() == "DCE.LH2701"]
    assert all(rule["fees"][name]["basis"] == "NOTIONAL_RATE" for name in ("open", "close_today"))
    return (
        D(rule["tick_size"]["amount"]),
        D(rule["multiplier"]["amount"]),
        D(rule["fees"]["open"]["notional_rate"]["value"]),
        D(rule["fees"]["close_today"]["notional_rate"]["value"]),
    )


def archived_examples(frozen, tick, parameters):
    results = []
    for run in json.loads(frozen.read_text())["runs"]:
        if run["run_id"] not in EXAMPLES:
            continue
        assert run["instrument"] == "DCE.LH2701"
        name, example_exit, provenance = EXAMPLES[run["run_id"]]
        (trace,) = [item["content"] for item in run["traces"] if item["task_key"] == "strategy"]
        snapshot = trace["input"]["snapshot"]
        (quote,) = snapshot["quote_records"]
        governed = snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
        assert D(governed["tick_size"]) == tick
        assert parameters == (
            D(governed["multiplier"]),
            D(governed["fees"]["open"]["value"]),
            D(governed["fees"]["close_today"]["value"]),
        )
        assert trace["status"] == "COMPLETED" and trace["output"]["decision"] == "NO_TRADE"
        assert trace["output"]["strategy_intent"].get("thesis") is not None
        sign, entry_side, _ = direction(name)
        entry = D(quote[entry_side + "_price"])
        exit_price = D(example_exit)
        gross, fee, baseline = money(entry, exit_price, sign, *parameters)
        _, _, stress = money(entry + sign * tick, exit_price - sign * tick, sign, *parameters)
        results.append(
            {
                "run_id": run["run_id"],
                "run_at": run["created_at"],
                "entry": entry,
                "hypothetical_exit": exit_price,
                "exit_provenance": provenance,
                "direction": name,
                "gross_cny": gross,
                "governed_fees_cny": fee,
                "base_net_cny": baseline,
                "stress_net_cny": stress,
                "strategy_output": trace["output"]["decision"],
            }
        )
    assert len(results) == len(EXAMPLES)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("paths", "ticks", "frozen", "rules", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    tick, *parameters = probe_rules(args.rules)
    exact_slippage = L1FillModel().slippage
    assert exact_slippage == 0
    observed = json.loads(args.paths.read_text())["paths"]
    assert len(observed) == 17
    positions = [
        (row, side, row[side]) for row in observed for side in ("LONG", "SHORT") if row[side]["status"] == "known_exit"
    ]
    needed = {path[field] for _, _, path in positions for field in ("entry_ns", "exit_ns")}
    book = read_book(args.ticks, needed)
    rows = defaultdict(list)
    for run, side, path in positions:
        sign, entry_side, exit_side = direction(side)
        entry, entry_qty = book[path["entry_ns"]][entry_side]
        exit_price, exit_qty = book[path["exit_ns"]][exit_side]
        assert entry_qty >= 1 and exit_qty >= 1
        assert D(path["entry"]) == entry + sign * tick and D(path["exit"]) == exit_price - sign * tick
        _, _, baseline = money(entry, exit_price, sign, *parameters)
        _, _, stress = money(entry + sign * tick, exit_price - sign * tick, sign, *parameters)
        assert stress == D(path["exit_net_cny"])
        rows[side].append(
            {
                "run_id": run["run_id"],
                "exit_reason": path["exit_reason"],
                "stop_unchanged": path["stop"],
                "entry_ns": path["entry_ns"],
                "exit_ns": path["exit_ns"],
                "entry_at_book": entry,
                "exit_at_book": exit_price,
                "book_plus_fees_net_cny": baseline,
                "one_extra_tick_each_leg_net_cny": stress,
            }
        )
    metrics = {
        side: {
            "trades_with_known_exit": len(items),
            "baseline_positive": sum(r["book_plus_fees_net_cny"] > 0 for r in items),
            "stress_positive": sum(r["one_extra_tick_each_leg_net_cny"] > 0 for r in items),
            "baseline_net_cny": sum(r["book_plus_fees_net_cny"] for r in items),
            "stress_net_cny": sum(r["one_extra_tick_each_leg_net_cny"] for r in items),
        }
        for side, items in rows.items()
    }
    result = {
        "status": "HISTORICAL_COST_SENSITIVITY_ONLY",
        "baseline_extra_cny_per_tonne_at_book": exact_slippage,
        "examples": archived_examples(args.frozen, tick, tuple(parameters)),
        "fixed_paths": metrics,
        "paths": rows,
        "activation_allowed": False,
        "production_writes": 0,
        "sha256": {
            name: sha256(getattr(args, name).read_bytes()).hexdigest() for name in ("paths", "ticks", "frozen", "rules")
        },
        "limits": [
            "Same entry/exit timestamps and stop triggers in both cost scenarios; no refit or inference of side before order.",
            "Local owner uses an L1 market-price fill model without an extra displacement, but plan and future book prices can differ.",
            "Historical paths use available-side quote depth only, no authoritative all-day limits/eligibility or simulated execution proof.",
        ],
    }
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n")
    print(json.dumps(metrics, default=str))


if __name__ == "__main__":
    main()
