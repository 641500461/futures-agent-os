"""One-factor frozen LH target-cost gate contrast; no model/API/DB/production."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from decimal import Decimal as D
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
OLD = ROOT / "evidence/arch-008/2026-12-07/structural-holdout"
spec = importlib.util.spec_from_file_location("fixed_exit_cost_contrast", OLD / "exit_audit.py")
exits = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exits)
generation = exits.path.generation
BLOCKER = "TARGET_DOES_NOT_COVER_STRESSED_COSTS"


def changed_gate(recorded, frozen):
    """Only edit the one target-cost blocker/status; leave risk/price fields intact."""
    variant = deepcopy(recorded)
    runs = {r["run_id"]: r for r in frozen["runs"]}
    changes = []
    net = generation.original_module().net
    for row in variant["rows"]:
        snapshot = runs[row["run_id"]]["snapshot"]
        for setup in row["setups"]:
            params = snapshot["proposal_reference_inputs"]["governed_simulation"]["rule_binding"]["parameters"]
            unstressed = net(params, D(setup["maximum_entry_price"]), D(setup["target"]), setup["direction"], stress=0)
            before = list(setup["blockers"])
            if BLOCKER in before and unstressed > 0:
                setup["blockers"].remove(BLOCKER)
                setup["status"] = "REJECTED" if setup["blockers"] else "CONDITIONAL_WATCH"
                changes.append(
                    dict(
                        run_id=row["run_id"],
                        direction=setup["direction"],
                        original_blockers=before,
                        variant_blockers=setup["blockers"],
                        added_watch=setup["status"] == "CONDITIONAL_WATCH",
                        target_net_actual_spread_and_fees_cny=str(unstressed),
                        original_target_net_plus_one_tick_each_leg_cny=setup["estimated_stressed_target_net_cny"],
                    )
                )
    return variant, changes


def describe(generated):
    setups = [s for r in generated["rows"] for s in r["setups"]]
    return dict(
        runs=len(generated["rows"]),
        branches=len(setups),
        statuses=Counter(s["status"] for s in setups),
        watch_directions=Counter(s["direction"] for s in setups if s["status"] == "CONDITIONAL_WATCH"),
        blocker_counts=Counter(b for s in setups for b in s["blockers"]),
    )


def evaluate(generated, frozen, streams, metadata, strict):
    # Isolated injection changes only archived generated branches fed to the exact
    # prior diagnostic. Helper files and original input are never mutated.
    with patch.object(exits.path.generation, "audit", return_value=generated):
        return exits.diagnostic(frozen, streams, metadata, strict=strict)


def annotate(result, frozen, added):
    runs = {r["run_id"]: r for r in frozen["runs"]}
    net = generation.original_module().net
    for row in result["rows"]:
        row["added_by_gate_variant"] = (row["run_id"], row["direction"]) in added
        if row["status"].startswith("RESOLVED_"):
            params = runs[row["run_id"]]["snapshot"]["proposal_reference_inputs"]["governed_simulation"][
                "rule_binding"
            ]["parameters"]
            entry, exit_price = D(row["displayed_entry"]), D(row["displayed_exit"])
            stressed = net(params, entry, exit_price, row["direction"], stress=1)
            actual = net(params, entry, exit_price, row["direction"], stress=0)
            assert stressed == D(row["stressed_net_cny"])
            row["same_path_cost_pair"] = dict(
                actual_spread_and_fees_net_cny=str(actual),
                plus_one_adverse_tick_each_leg_net_cny=str(stressed),
                extra_tick_effect_cny=str(stressed - actual),
                retrospective_mark=row["status"] == "RESOLVED_RETROSPECTIVE_CLOSE_MARK",
            )
    result["added_branch_statuses"] = {
        arm: dict(Counter(r["status"] for r in result["rows"] if r["arm"] == arm and r["added_by_gate_variant"]))
        for arm in ["workflow_finished", "snapshot_plus_180_seconds"]
    }
    return result


def load():
    original = json.loads((OLD / "exit-full-result.json").read_text())
    verification = json.loads((OLD / "verification.json").read_text())
    assert generation.sha(OLD / "generation-audit.json") == verification["sha256"]["generation-audit.json"]
    assert generation.sha(OLD / "exit_audit.py") == original["code_sha256"]
    frozen = json.loads(generation.PRIVATE.read_text())
    assert generation.sha(generation.PRIVATE) == original["input"]["sha256"]
    recorded = json.loads((OLD / "generation-audit.json").read_text())
    recomputed = generation.audit(frozen)
    assert recorded["rows"] == recomputed["rows"] and recorded["summary"] == recomputed["summary"]
    exits.path.SOURCES = [ROOT / m["path"] for m in original["source_metadata"]]
    for path, meta in zip(exits.path.SOURCES, original["source_metadata"]):
        assert generation.sha(path) == meta["sha256"]
    streams, metadata = exits.path.load_sources()
    assert metadata == original["source_metadata"]
    return frozen, recorded, streams, metadata, original


def run():
    frozen, baseline, streams, metadata, original = load()
    variant, changes = changed_gate(baseline, frozen)
    added = {(r["run_id"], r["direction"]) for r in changes if r["added_watch"]}
    strict_base = evaluate(baseline, frozen, streams, metadata, True)
    sparse_base = evaluate(baseline, frozen, streams, metadata, False)
    assert strict_base["rows"] == original["rows"] and strict_base["summary"] == original["summary"]
    assert sparse_base["rows"] == original["gap_sensitivity"]["rows"]
    outputs = {}
    for name, strict, base in [("strict", True, strict_base), ("sparse_sensitivity", False, sparse_base)]:
        outputs[name] = dict(
            baseline=annotate(base, frozen, set()),
            variant=annotate(evaluate(variant, frozen, streams, metadata, strict), frozen, added),
        )
    return dict(
        method="LH_TARGET_COST_GATE_SINGLE_FACTOR_V1",
        baseline_generation=describe(baseline),
        variant_generation=describe(variant),
        changed_cost_gate_branches=len(changes),
        added_watches=len(added),
        changes=changes,
        paired_diagnostics=outputs,
        source_metadata=metadata,
        input_sha256=generation.sha(generation.PRIVATE),
        protocol_sha256=generation.sha(HERE / "threshold-protocol.json"),
        original_source_sha256={
            str(p.relative_to(ROOT)): generation.sha(p)
            for p in [
                OLD / "audit.py",
                OLD / "path_audit.py",
                OLD / "exit_audit.py",
                OLD / "exit-protocol.json",
                OLD / "exit-sensitivity-protocol.json",
                generation.ORIGINAL / "shortlist.py",
                generation.ORIGINAL.parent / "candidate-replay/economics.py",
            ]
        },
        semantics="One-factor retrospective paired diagnostic only. Every row is an overlapping independent "
        "branch/latency arm, not portfolio or actual fill. Same source-event paths, original one-tick "
        "risk, triggers and fixed exits; only target-cost eligibility changes. Unresolved stays unknown. "
        "Retrospective close marks remain separate. No expected-return, strategy qualification or routing authority.",
        assigned_model="gpt-6.1-sol",
        assigned_reasoning_effort="medium",
        actual_model="NOT_EXPOSED",
        actual_reasoning_effort="NOT_EXPOSED",
        provider_calls=0,
        model_calls=0,
        database_calls=0,
        production_writes=0,
        candidate_ready=False,
        execution_authority=False,
    )


def main():
    result = run()
    result["audit_script_sha256"] = generation.sha(Path(__file__))
    (HERE / "threshold-result.json").write_text(json.dumps(result, indent=2) + "\n")
    print(
        json.dumps(
            {
                k: result[k]
                for k in [
                    "baseline_generation",
                    "variant_generation",
                    "changed_cost_gate_branches",
                    "added_watches",
                    "changes",
                ]
            },
            indent=2,
        )
    )
    print(
        json.dumps(
            {k: {p: v[p]["summary"] for p in ["baseline", "variant"]} for k, v in result["paired_diagnostics"].items()},
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
