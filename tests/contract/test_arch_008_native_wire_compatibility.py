"""Offline native wire compatibility and local cross-field validation."""

# ruff: noqa: F811
from unittest.mock import Mock
import pytest
from futures_agent_os.adapters import arch008_native_research as native
from futures_agent_os.adapters import codex_app_server as transport
from test_arch_008_current_daily import source, authority_for, backend  # noqa:F401
from test_arch_008_research_proposals import native_transport, native_response_item
from test_mvp_r_003_contracts import hypothesis as synthetic_hypothesis
from futures_agent_os.research_experiment import current_ag_daily as current


@pytest.mark.parametrize(
    "direction,family,valid",
    [
        ("FOLLOW", "MOMENTUM_CONTINUATION", True),
        ("INVERT", "MEAN_REVERSION", True),
        ("FOLLOW", "MEAN_REVERSION", False),
        ("INVERT", "MOMENTUM_CONTINUATION", False),
    ],
)
def test_current_wire_is_supported_and_family_direction_checked_locally(source, monkeypatch, direction, family, valid):
    dataset = source[0]()
    episode = current.issue_current_daily_episode(
        dataset,
        authority=authority_for(dataset),
        provider_contract_sha256="c" * 64,
        config=backend.governed.frozen._validation_config(),
        cost_assumption_ref="cost:scenario",
        rule_ref="rule:actual",
    )
    item = native_response_item(synthetic_hypothesis())
    item.update(
        primary_metric="signal_accuracy",
        direction=direction,
        family=family,
        market_condition=episode.contract.market_state,
        cost_assumption_ref=episode.contract.cost_ref.uri,
        threshold=str(episode.config.signal_threshold),
        supporting_evidence_refs=[episode.contract.dataset_ref.uri],
        strongest_counter_evidence_refs=[episode.contract.rule_ref.uri],
    )
    seen = []
    work = native.SupportedNativeWorkloads(
        native_transport({"status": "PROPOSED", "reason": "Synthetic fixture", "hypotheses": [item]}, seen)
    )
    compiled = Mock(return_value="typed-proposal-fixture")
    monkeypatch.setattr(work, "_hypothesis", compiled)
    kwargs = dict(
        validation_config=episode.config,
        criterion_policy=current.CURRENT_POLICY,
        advisory_horizon={"target_close": "2026-11-05T07:00:00Z"},
        observation_evidence=current.current_observation_evidence(episode),
    )
    if valid:
        assert work.generate_hypotheses(episode.contract, native.StructuredModelConfig("gpt-6.1-sol", "low"), **kwargs)[
            0
        ] == ("typed-proposal-fixture",)
        compiled.assert_called_once()
    else:
        with pytest.raises(ValueError, match="FAMILY_DIRECTION_MISMATCH"):
            work.generate_hypotheses(episode.contract, native.StructuredModelConfig("gpt-6.1-sol", "low"), **kwargs)
        compiled.assert_not_called()
    forbidden = {"allOf", "not", "dependentRequired", "dependentSchemas", "if", "then", "else"}

    def check(node):
        if isinstance(node, dict):
            assert not forbidden.intersection(node)
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    check(seen[0]["output_schema"])
    assert "arch008-native-current-ag-daily/3" in seen[0]["input"]


@pytest.mark.parametrize(
    "error,code,status",
    [
        (
            {
                "message": "secret must not appear",
                "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 400}},
                "extra": "secret",
            },
            "httpConnectionFailed",
            400,
        ),
        ({"message": "secret", "codexErrorInfo": "badRequest"}, "badRequest", None),
        ({"message": "secret", "codexErrorInfo": "secret"}, "NOT_EXPOSED", None),
    ],
)
def test_provider_error_retains_only_allowlisted_structure(error, code, status):
    observed = transport._bounded_provider_failure(error)
    assert observed == {"stage": "PROVIDER_TURN_COMPLETED", "error_observed": True, "code": code, "http_status": status}
    assert "secret" not in str(observed)


def test_official_failed_turn_records_safe_error_without_usage_or_messages(monkeypatch):
    from types import SimpleNamespace
    from test_mvp_r_002_capability_probe_contracts import _install_fake_sdk, _official_payload, _Dump

    _install_fake_sdk(monkeypatch, conflict=False)
    installed = transport.CodexClient

    class FailedClient(installed):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.events = [
                SimpleNamespace(
                    method="turn/completed",
                    payload=SimpleNamespace(
                        turn=_Dump(
                            {
                                "status": "failed",
                                "error": {"message": "secret free text", "codexErrorInfo": "badRequest"},
                            }
                        )
                    ),
                )
            ]

    monkeypatch.setattr(transport, "CodexClient", FailedClient)
    response = transport.OfficialCodexAppServerTransport()(_official_payload())
    assert response["status"] == "failed" and response["usage"] is None
    assert response["final_texts"] == []
    assert response["provider_failure"]["code"] == "badRequest"
    assert "secret" not in str(response)


@pytest.mark.parametrize(
    "output,total,accepted",
    [(4001, 32001, True), (1, 50000, True), (50000, 50000, True), (1, 50001, False), (50001, 50001, False)],
)
def test_current_native_observed_output_and_total_boundaries(output, total, accepted):
    record = {}
    response = {
        "status": "completed",
        "usage": {
            "inputTokens": total - output,
            "outputTokens": output,
            "totalTokens": total,
        },
    }
    request = {"max_output_tokens": 50000, "model_budget_policy": native.native_model_budget_policy()}
    call = native.RecordingBoundedTransport(lambda _: response, record)
    if accepted:
        assert call(request) == response
        assert record["token_budget_warnings"][0]["max_total_tokens"] == 50000
    else:
        with pytest.raises(ValueError, match="TOKEN_BUDGET_EXCEEDED"):
            call(request)


def test_current_native_default_and_explicit_frozen_request_policy():
    from futures_agent_os.agent_orchestration.research_refresh import qualification_fixture
    from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy
    from test_arch_008_research_refresh import validation

    config = validation.__wrapped__()
    episode, compiler = qualification_fixture(config, instrument="DCE.I2701")
    active = native.compiled_task_request(episode, native.StructuredModelConfig("gpt-6.1-sol", "low"), **compiler)
    legacy = native.compiled_task_request(
        episode, native.StructuredModelConfig("gpt-6.1-sol", "low", max_output_tokens=4000), **compiler
    )
    assert active["max_output_tokens"] == 50000
    assert active["model_budget_policy"] == native.native_model_budget_policy()
    assert legacy["max_output_tokens"] == 4000
    assert legacy["model_budget_policy"] == model_budget_policy()
    for key in active.keys() - {"max_output_tokens", "model_budget_policy"}:
        assert active[key] == legacy[key]
    with pytest.raises(ValueError, match="OUTPUT_BUDGET_INVALID"):
        native.compiled_task_request(
            episode, native.StructuredModelConfig("gpt-6.1-sol", "low", max_output_tokens=50001), **compiler
        )


def test_explicit_frozen_native_policy_keeps_original_observed_limits():
    from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy

    request = {"max_output_tokens": 4000, "model_budget_policy": model_budget_policy()}
    for output, total in [(4000, 32000), (1, 32001), (4001, 5000)]:
        response = {
            "status": "completed",
            "usage": {
                "inputTokens": total - output,
                "outputTokens": output,
                "totalTokens": total,
            },
        }
        call = native.RecordingBoundedTransport(lambda _: response, {})
        if output == 4000:
            assert call(request) == response
        else:
            with pytest.raises(ValueError, match="TOKEN_BUDGET_EXCEEDED"):
                call(request)
