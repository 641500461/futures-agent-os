"""Regression for candidate-only operator explanation; no provider/DB writes."""

import importlib.util
from pathlib import Path

MODULE = Path(__file__).resolve().parents[2] / "src/futures_agent_os/channel_gateway/lh_i_operator_overview.py"
spec = importlib.util.spec_from_file_location("candidate_lh_i_overview", MODULE)
overview = importlib.util.module_from_spec(spec)
spec.loader.exec_module(overview)


def test_background_gap_does_not_replace_selected_contract():
    binding = {"strategy_ref": "grok-bot-discretionary-v1", "scope": {"instrument": "DCE.LH2701"}}
    assessment = {"binding": binding, "status": "DATA_SUFFICIENT", "gaps": [], "contract_sha256": "a" * 64}
    result = overview.summarize_strategy_data(
        [
            {
                "kind": "OPPORTUNITY_SCAN",
                "run_id": "current",
                "strategy_data_assessment": assessment,
                "strategy_data_assessments": [assessment],
                "background_research_outcome": {
                    "research": {"status": "FAILED", "gating": False, "reason": "PROVIDER_FAILED", "binding": binding}
                },
            }
        ]
    )
    assert result["selected_contract"]["status"] == "DATA_SUFFICIENT"
    assert result["selected_contract"]["gaps"] == []
    assert result["background_research"]["research"]["gating"] is False
    assert result["background_research"]["research"]["reason"] == "PROVIDER_FAILED"
    assert "owner" in result["interpretation"]


def test_exact_contract_gap_and_unregistered_binding_remain_visible():
    assessment = {
        "status": "NO_ELIGIBLE_CANDIDATE",
        "binding": {"strategy_version": "unknown"},
        "gaps": ["UNREGISTERED_STRATEGY_DATA_CONTRACT"],
    }
    result = overview.summarize_strategy_data([{"kind": "OPPORTUNITY_SCAN", "strategy_data_assessment": assessment}])
    assert result["selected_contract"]["binding"] == assessment["binding"]
    assert result["selected_contract"]["gaps"] == assessment["gaps"]
    assert result["selected_contract"]["contract_sha256"] is None


def test_no_latest_assessment_does_not_reuse_old_or_invent_global_gap():
    for artifacts in (
        [],
        [{"kind": "OPPORTUNITY_SCAN"}],
        [{"kind": "FULL_PLAN", "strategy_data_assessment": {"status": "DATA_SUFFICIENT"}}],
    ):
        result = overview.summarize_strategy_data(artifacts)
        assert result["state"] == "NOT_OBSERVED_FOR_LATEST_WORKFLOW"
        assert result["selected_contract"] is None
        assert result["contracts"] == []
