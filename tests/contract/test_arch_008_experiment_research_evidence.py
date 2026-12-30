"""Synthetic measurements test projection; no market/provider/authority claims."""

from copy import deepcopy
from datetime import datetime, UTC
import json
from types import SimpleNamespace

from futures_agent_os.agent_orchestration.arch_experts import prompt
from futures_agent_os.agent_orchestration.arch_shadow import digest
from futures_agent_os.agent_orchestration.research_model_view import research_model_view, BAR_COLUMNS
from futures_agent_os.agent_orchestration.research_proposals import (
    ResearchProposalProjection,
    candidate_research_gaps,
    experiment_research_evidence,
)
from test_arch_008_research_model_view import snapshot


def measured_payload():
    """Deliberately synthetic raw loss / retained comparison, never real returns."""
    manifest = [{"fold_index": i, "signal_count": 6, "config_sha256": "fixture-config"} for i in (1, 2)]
    return {
        "content_sha256": "fixture-payload",
        "criterion_policy": "synthetic-registered-policy",
        "verdict_scope": "STOPPED_COMPARISONS_ONLY_NO_STRATEGY_QUALIFICATION",
        "mode": "RETROSPECTIVE_SEALED_REPLAY",
        "tradable": False,
        "promotion_allowed": False,
        "record_count": 40,
        "stopped_policy_metrics": {
            "evaluated_folds": 2,
            "oos_signal_count": 12,
            "strategy_qualification": False,
            "tradable": False,
            "promotion_allowed": False,
            "stopped_oos_metrics": {
                "signal_accuracy": "0.75",
                "control_signal_accuracy": "0.25",
                "stressed_net_return": "0.15",
                "control_stressed_net_return": "-0.20",
            },
        },
        "treatment_metric_view": {
            "schema_version": "synthetic-treatment-metric-view",
            "treatment_direction": "FOLLOW",
            "raw_computation_direction": "FOLLOW",
            "fold_count": 2,
            "stop_after_failures": 2,
            "metrics": [
                ["fold_manifest", json.dumps(manifest)],
                ["fold_1_proxy_net_return", "-0.10"],
                ["fold_2_proxy_net_return", "0.05"],
                ["stressed_net_return", "-0.30"],
                ["stressed_net_return_unit", "ratio"],
                ["counterfactual_stressed_net_return", "0.20"],
                ["oos_daily_close_proxy_max_drawdown_ratio", "0.25"],
                ["oos_daily_close_proxy_max_drawdown_ratio_unit", "ratio"],
                ["full_window_signal_count", "30"],
                ["oos_signal_count", "12"],
            ],
            "lineage": [{"raw_tool": "fixture-tool", "raw_source_refs": ["fixture:source"]}],
        },
        "validation_config_value": {"round_trip_cost_bps": "2", "slippage_bps": "1", "stress_multipliers": ["2"]},
        "plan": {"stop_rule": "synthetic-stop-after-two-failures"},
        "result": {
            "complete": True,
            "evaluator_future_data_present": False,
            "limitations": ["synthetic-unheld-out", "synthetic-raw-loss-must-remain-visible"],
            "tool_runs": [
                {"tool": tool, "status": "SUCCESS", "warnings": ["fixture-only"], "source_refs": ["fixture:source"]}
                for tool in [
                    "l0_signal_test",
                    "l1_bar_backtest",
                    "walk_forward_test",
                    "cost_slippage_stress",
                    "counterfactual_test",
                ]
            ],
        },
    }


def test_role_boundary_describes_proposal_through_existing_fullphase_and_owner_only():
    value = prompt("main_select")
    assert "No candidate may reach an owner in this release" not in value
    for required in [
        "This role never invokes an owner or grants execution permission",
        "proposal only",
        "separately qualified full-plan phase",
        "mandatory independent reviews",
        "canonical deterministic owner under its own current authority",
        "No live trading",
    ]:
        assert required in value


def test_complete_measurements_keep_all_folds_raw_negatives_costs_limits_and_bindings():
    payload = measured_payload()
    original = deepcopy(payload)
    evidence = experiment_research_evidence(payload, "fixture:experiment")
    assert evidence["status"] == "COMPLETE"
    assert evidence["raw_treatment_metric_view"] == payload["treatment_metric_view"]
    assert evidence["stopped_policy_metrics"] == payload["stopped_policy_metrics"]
    assert evidence["validation_config"] == payload["validation_config_value"]
    assert evidence["stop_rule"] == payload["plan"]["stop_rule"]
    assert evidence["limitations"] == payload["result"]["limitations"]
    assert evidence["full_payload_binding"]["sha256"] == digest(payload)
    assert evidence["full_payload_binding"]["experiment_ref"] == "fixture:experiment"
    assert evidence["tool_statuses"] == payload["result"]["tool_runs"]
    assert evidence["tradable"] is False and evidence["promotion_allowed"] is False
    assert evidence["stopped_policy_metrics"]["strategy_qualification"] is False
    assert payload == original


def test_all40_synthetic_facts_negatives_owner_and_learning_survive_model_view():
    source = snapshot()
    evidence = experiment_research_evidence(measured_payload(), "fixture:experiment")
    source["research_experiment_results"][0]["research_evidence"] = evidence
    original = deepcopy(source)
    view = research_model_view(source)
    assert view["research_experiment_results"][0]["research_evidence"] == evidence
    assert len(view["research_experiment_results"]) == 121
    assert [r["verdict"] for r in view["research_experiment_results"]] == ["REJECT"] * 121
    assert view["research_data"]["bar_table"]["rows"] == [[b[k] for k in BAR_COLUMNS] for b in source["research_bars"]]
    for key in ["portfolio_facts", "risk_facts", "quote_records", "learning_inputs"]:
        assert view[key] == source[key]
    assert source == original


def test_overflow_returns_no_partial_measurements_and_fails_closed_only_explicit_marker():
    payload = measured_payload()
    payload["treatment_metric_view"]["metrics"].append(["oversize-fixture", "x" * 40000])
    evidence = experiment_research_evidence(payload, "fixture:experiment")
    assert evidence["status"] == "INCOMPLETE" and evidence["reason"] == "RESEARCH_EVIDENCE_BYTE_BOUND"
    assert "stopped_policy_metrics" not in evidence and "raw_treatment_metric_view" not in evidence
    assert evidence["full_payload_binding"]["sha256"] == digest(payload)
    source = snapshot()
    binding = source["research_proposals"][0]["research_binding"]
    source["research_experiment_results"] = [{"binding": binding, "verdict": "ACCEPT", "research_evidence": evidence}]
    assert candidate_research_gaps(source, binding) == ["NEED_MORE_DATA:EXPERIMENT_EVIDENCE_INCOMPLETE"]
    source["research_experiment_results"][0].pop("research_evidence")
    assert candidate_research_gaps(source, binding) != ["NEED_MORE_DATA:EXPERIMENT_EVIDENCE_INCOMPLETE"]


def test_legacy_absent_measurements_never_acquire_synthetic_values_or_qualification():
    evidence = experiment_research_evidence(
        {"criterion_policy": "legacy", "verdict_scope": "research-only"}, "fixture:legacy"
    )
    assert "stopped_policy_metrics" not in evidence and "raw_treatment_metric_view" not in evidence
    assert "tradable" not in evidence and "promotion_allowed" not in evidence
    assert "NO_CURRENT_EDGE_OR_EXECUTION_AUTHORITY" in evidence["authority"]


def test_sql_projection_exposes_source_bound_measurements_without_queries_or_payload_mutation():
    payload = measured_payload()
    original = deepcopy(payload)
    binding = snapshot()["research_proposals"][0]["research_binding"]
    row = {
        "payload": payload,
        "experiment_ref": "fixture:experiment",
        "binding": binding,
        "verdict": "ACCEPT",
        "semantic_sha256": "fixture-semantic",
        "recorded_at": datetime(2026, 1, 1, tzinfo=UTC),
    }

    class Result:
        def __init__(self, rows=(), scalar=None):
            self.rows, self.scalar = rows, scalar

        def scalar_one(self):
            return self.scalar

        def mappings(self):
            return self

        def all(self):
            return self.rows

    class Connection:
        def execute(self, sql, params=None):
            value = str(sql)
            assert value.lower().startswith("select ")
            if "to_regclass" in value:
                return Result(scalar="agent_shadow.research_proposal")
            if "FROM agent_shadow.research_proposal_experiment" in value:
                return Result(rows=[row])
            return Result()

    projected = ResearchProposalProjection(account_id="fixture", strategy_ref="fixture")(
        Connection(),
        SimpleNamespace(decision_scope="fixture", instrument="SHFE.AG2612"),
        datetime(2026, 1, 2, tzinfo=UTC),
    )
    result = projected["research_experiment_results"][0]
    assert result["research_evidence"]["stopped_policy_metrics"] == payload["stopped_policy_metrics"]
    assert result["research_evidence"]["full_payload_binding"]["sha256"] == digest(payload)
    assert result["activation_allowed"] is False
    assert payload == original
