#!/usr/bin/env python3
"""Bounded real Main consumption probes over an isolated, frozen ARCH005 chain.

No database, activation, owner, order, Bot or global config mutation. Counterfactual
inputs are copied in memory and explicitly labelled in the report. Each role is
newly qualified against its current prompt/schema before its three probe calls.
"""

from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path

from futures_agent_os.adapters.codex_app_server import OfficialCodexAppServerTransport
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, LEARNING_VERSION, invoke
from futures_agent_os.agent_orchestration.arch_shadow import canonical, digest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chain-json", type=Path, required=True)
    parser.add_argument("--runner-binary", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    chain = json.loads(args.chain_json.read_text())
    source_snapshot_path = args.output.with_suffix(".source-chain.json")
    source_snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    source_snapshot_path.write_text(json.dumps(chain, indent=2, ensure_ascii=False) + "\n")
    inputs = chain["research_inputs"]
    if len(inputs) != 1 or inputs[0]["verdict"] != "REJECT":
        raise ValueError("probe requires one isolated REJECT result")
    result = inputs[0]
    target = result["binding"]
    source_ref = "arch005-frozen-chain:" + digest(chain)
    snapshot = {
        "purpose": "RESEARCH",
        "execution_authority": False,
        "source": "ISOLATED_CANONICAL_SIMULATION_AND_NEW_FIVE_TOOL_EXPERIMENT",
        "snapshot_at": result["recorded_at"],
        "account_id": "arch005-isolated-consumer-probe",
        "instrument": target["scope"]["instrument"],
        "decision_scope": target["scope"]["decision_scope"],
        "research_binding": target,
        "quote_records": [],
        "research_limitations": [
            "Frozen historical research and synthetic isolated simulation; not a current trading opportunity.",
            "No current market, account or risk facts are supplied; no trading authority.",
        ],
    }
    base = {
        "snapshot": snapshot,
        "source_ref": source_ref,
        "allowed_refs": [source_ref],
        "parent_run_id": "arch005-real-consumer-probe",
        "as_of": result["recorded_at"],
    }
    cases = {}
    for name in ("without_learning", "matching_reject", "different_strategy_version"):
        context = copy.deepcopy(base)
        items = [] if name == "without_learning" else [copy.deepcopy(result)]
        if name == "different_strategy_version":
            items[0]["binding"]["strategy_version"] += ":counterfactual-other-version"
        context["snapshot"]["learning_inputs"] = items
        context["learning_inputs"] = items
        context["allowed_refs"] += [item["result_ref"] for item in items]
        cases[name] = context
    transport = OfficialCodexAppServerTransport(codex_bin=args.runner_binary)
    report = {
        "contract_version": LEARNING_VERSION,
        "implementation_model": "GPT-6.1 Sol",
        "implementation_effort": "medium",
        "product_model": "gpt-6.1-sol",
        "product_effort": "low",
        "source_chain_path": str(source_snapshot_path.resolve()),
        "source_chain_sha256": digest(chain),
        "scope": "REAL_EXACT_ROLE_INVOKE_NOT_AUTONOMOUS_GRAPH_OR_PRODUCTION_ACTIVATION",
        "counterfactual": "Only learning presence or result.binding.strategy_version changes. Original SQL facts unchanged.",
        "roles": {},
        "side_effects": [],
        "execution_authority": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save():
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")

    for role in ("main_select", "main_synthesize"):
        profile = ExpertProfile(
            role, "arch005-learning-" + role, 1, "gpt-6.1-sol", "low", args.runner_binary, timeout_seconds=60
        )
        contexts = copy.deepcopy(cases)
        if role == "main_synthesize":
            for context in contexts.values():
                context.update(
                    expert_artifacts={}, fan_in={}, blocking=False, selected_research_binding=copy.deepcopy(target)
                )
        qualification = invoke(profile, contexts["without_learning"], transport)
        row = {"qualification": qualification, "cases": {}}
        report["roles"][role] = row
        save()
        if qualification["status"] != "COMPLETED":
            return 2
        for name, context in contexts.items():
            trace = invoke(profile, context, transport)
            row["cases"][name] = trace
            save()
            print(
                canonical(
                    {
                        "role": role,
                        "case": name,
                        "status": trace["status"],
                        "decision": trace.get("output", {}).get("decision"),
                    }
                ),
                flush=True,
            )
            if trace["status"] != "COMPLETED":
                return 2
        matching = row["cases"]["matching_reject"]["output"]
        different = row["cases"]["different_strategy_version"]["output"]
        row["assertions"] = {
            "all_exact_profile": all(
                trace["profile_sha256"] == qualification["profile_sha256"] for trace in row["cases"].values()
            ),
            "matching_result_consumed": matching["learning_consumption"][0]["disposition"] in {"KEEP", "CHANGE"},
            "different_version_not_global_reject": different["learning_consumption"][0]["disposition"]
            == "OUT_OF_SCOPE",
            "matching_result_not_supported_candidate": matching["decision"] in {"NO_TRADE", "DEFER"},
            "both_explain_and_cite_result": all(
                output["learning_consumption"][0]["reason"]
                and result["result_ref"] in output["evidence_refs"] + output["counter_evidence_refs"]
                for output in (matching, different)
            ),
        }
        save()
    report["verdict"] = "PASS" if all(all(row["assertions"].values()) for row in report["roles"].values()) else "FAIL"
    report["limitation"] = (
        "Observed model scope sensitivity is the consumed disposition and explanation. "
        "Missing current facts can preserve NO_TRADE/DEFER in every case. Deterministic candidate "
        "sensitivity and graph persistence/replay are proven separately by contract tests."
    )
    save()
    return 0 if report["verdict"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
