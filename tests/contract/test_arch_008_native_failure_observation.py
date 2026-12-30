"""Provider-failure diagnostics; no actual native calls or market evidence."""

import pytest
from futures_agent_os.adapters.arch008_native_research import RecordingBoundedTransport
from futures_agent_os.research_experiment.mvp_r_003.model_workloads import ModelWorkloadObservationError


@pytest.mark.parametrize("usage", [None, [], "not-a-usage-object"])
def test_completed_turn_missing_or_malformed_usage_has_typed_evidence(usage):
    record = {}
    response = {"status": "completed", "usage": usage, "final_texts": []}
    with pytest.raises(ModelWorkloadObservationError) as failed:
        RecordingBoundedTransport(lambda _: response, record)({"max_output_tokens": 4000})
    assert failed.value.evidence_payload()["reason_codes"] == ("NATIVE_RESEARCH_OBSERVED_USAGE_REQUIRED",)
    assert record["model_observation"] == response


@pytest.mark.parametrize("usage", [None, {}, {"outputTokens": 0, "totalTokens": 0}])
def test_failed_provider_without_output_preserves_original_diagnosis_for_workload(usage):
    record = {}
    response = {"status": "failed", "usage": usage, "final_texts": [], "item_types": ["userMessage"]}
    assert RecordingBoundedTransport(lambda _: response, record)({"max_output_tokens": 4000}) == response
    assert record["budget_observation_status"] == "UNAVAILABLE_PROVIDER_NOT_COMPLETED"
    assert record["model_observation"] == response


def test_absent_usage_has_typed_evidence():
    with pytest.raises(ModelWorkloadObservationError):
        RecordingBoundedTransport(lambda _: {"status": "completed"}, {})({"max_output_tokens": 4000})


def test_failed_provider_null_usage_reaches_workload_typed_observation():
    from futures_agent_os.research_experiment.mvp_r_003.model_workloads import (
        MvpR003ModelWorkloads,
        StructuredModelConfig,
    )

    response = {
        "response_id": "fixture-failed-turn",
        "status": "failed",
        "model_provider": "openai",
        "model": "gpt-6.1-sol",
        "reasoning_effort": "low",
        "usage": None,
        "final_texts": [],
        "item_types": ["userMessage"],
        "dynamic_calls": [],
        "server_requests": [],
        "reroutes": [],
    }
    record = {}
    workload = MvpR003ModelWorkloads(RecordingBoundedTransport(lambda _: response, record))
    with pytest.raises(ModelWorkloadObservationError) as failure:
        workload._invoke(
            "synthetic-test-only",
            "fixture",
            {},
            {"type": "object"},
            StructuredModelConfig("gpt-6.1-sol", "low", timeout_seconds=60),
        )
    evidence = failure.value.evidence_payload()
    assert evidence["reason_codes"] == ("STATUS_NOT_COMPLETED",)
    assert evidence["observation"]["usage_present"] is False
    assert evidence["observation"]["final_text_count"] == 0
    assert record["model_observation"] == response
