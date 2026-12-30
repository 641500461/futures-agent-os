"""Connection availability isolation; synthetic SDK and graph fixtures only."""

import json
from types import SimpleNamespace
import pytest

from futures_agent_os.adapters import codex_app_server as sdk
from futures_agent_os.agent_orchestration import arch_experts as experts
from openai_codex.errors import TransportClosedError
from test_arch_003_experts import Transport, MemoryJournal
from test_arch_008_strategy_data_graph import graph
from test_mvp_r_002_capability_probe_contracts import _install_fake_sdk, _official_payload


def profile(role="strategy"):
    return experts.ExpertProfile(role, "isolation-fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", timeout_seconds=60)


@pytest.mark.parametrize(
    "error,issue",
    [
        (TransportClosedError("do not persist private://secret"), "TRANSPORT_UNAVAILABLE"),
        (sdk.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError"), "LOCAL_TIMEOUT"),
    ],
)
def test_unavailability_keeps_failure_code_without_free_text(error, issue):
    def fail(request):
        raise error

    trace = experts.invoke(profile(), {"allowed_refs": []}, fail)
    assert trace["availability_issue"] == issue
    assert trace["failure_code"] == type(error).__name__
    assert "private://" not in json.dumps(trace)


@pytest.mark.parametrize("role", ["strategy", "pre_trade_critic", "portfolio", "risk_analyst"])
def test_required_transport_failure_skips_synthesis_and_next_request_recovers(tmp_path, role):
    class FailOnce(Transport):
        unavailable = True

        def __call__(self, request):
            if self.unavailable and f"role={role}." in request["instructions"]:
                raise TransportClosedError("synthetic private transport failure")
            return super().__call__(request)

    fake = FailOnce()
    owner, data, now, _ = graph(tmp_path, fake)
    first = owner.run(data, now, MemoryJournal(), "failed-request")
    assert first["evaluation_status"] == "NOT_EVALUATED"
    assert first["candidate_ready"] is False
    assert first["decision"] == "DEFER"
    assert first.get("artifact_registry"), "completed partial artifacts must survive the unavailable role"
    assert "main_synthesize" not in first["traces"]
    assert first["traces"][role]["availability_issue"] == "TRANSPORT_UNAVAILABLE"
    fake.unavailable = False
    second = owner.run(data, now, MemoryJournal(), "fresh-request")
    assert second["candidate_ready"], second
    assert "evaluation_status" not in second


@pytest.mark.parametrize("role", ["market_regime", "research"])
def test_optional_failure_is_visible_background_but_not_a_veto(tmp_path, role):
    class OptionalFailure(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise TransportClosedError("synthetic optional")
            return super().__call__(request)

    fake = OptionalFailure()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "optional")
    assert result["candidate_ready"], result
    assert "evaluation_status" not in result
    assert result["background_research_outcome"][role]["gating"] is False
    assert "main_synthesize" in result["traces"]


@pytest.mark.parametrize("role", ["main_select", "main_synthesize"])
def test_main_failure_is_not_market_opinion(tmp_path, role):
    class MainFailure(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise TransportClosedError("synthetic main unavailable")
            return super().__call__(request)

    fake = MainFailure()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "main-failure")
    assert result["evaluation_status"] == "NOT_EVALUATED"
    assert result["candidate_ready"] is False
    assert result["availability_roles"] == [role]


@pytest.mark.parametrize(
    "status,code,issue",
    [
        ("failed", "httpConnectionFailed", "TRANSPORT_UNAVAILABLE"),
        ("failed", "serverOverloaded", "PROVIDER_UNAVAILABLE"),
        ("failed", "NOT_EXPOSED", "PROVIDER_UNAVAILABLE"),
        ("timed_out", "NOT_EXPOSED", "PROVIDER_UNAVAILABLE"),
        ("failed", "badRequest", None),
        ("failed", "contextWindowExceeded", None),
    ],
)
def test_terminal_receipt_and_contract_failures_are_distinct(status, code, issue):
    def response(request):
        item = Transport()(request)
        item.update(status=status, provider_failure={"code": code})
        return item

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, response)
    assert trace.get("availability_issue") == issue
    assert trace["failure_code"] == "ValueError"


def test_success_identity_or_json_validation_errors_are_not_unavailable():
    def fail(request):
        item = Transport()(request)
        item["final_texts"] = ["not json"]
        return item

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, fail)
    assert trace["failure_code"] == "JSONDecodeError"
    assert "availability_issue" not in trace

    def mismatch(request):
        item = Transport()(request)
        item.update(status="failed", model="wrong-model", availability_issue="TRANSPORT_UNAVAILABLE")
        return item

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, mismatch)
    assert "availability_issue" not in trace


def sdk_setup(monkeypatch, *, finish="success", wrong_turn=False, malformed=False, terminal_code="badRequest"):
    from test_mvp_r_002_capability_probe_contracts import _Dump

    _install_fake_sdk(monkeypatch, conflict=False)
    callbacks = []

    class Timer:
        def __init__(self, seconds, callback):
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            pass

    base = sdk.CodexClient

    class Client(base):
        calls = 0

        def next_turn_notification(self, turn):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    method="error",
                    payload=_Dump(
                        {
                            "turnId": "other" if wrong_turn else "turn",
                            "threadId": "thread",
                            "willRetry": True,
                            "error": {
                                "message": "sampling_error=workspace routing discovery timed out; private://do-not-retain-token",
                                "codexErrorInfo": "other",
                            },
                        }
                    ),
                )
            if malformed:
                raise ValueError("synthetic schema failure after recovered retry")
            if finish == "timeout":
                callbacks[0]()
                raise TransportClosedError("synthetic close")
            if finish == "bad_request":
                return SimpleNamespace(
                    method="turn/completed",
                    payload=SimpleNamespace(
                        turn=_Dump(
                            {
                                "status": "failed",
                                "error": {"codexErrorInfo": terminal_code, "message": "private://do-not-retain-token"},
                            }
                        )
                    ),
                )
            return super().next_turn_notification(turn)

    monkeypatch.setattr(sdk, "Timer", Timer)
    monkeypatch.setattr(sdk, "CodexClient", Client)


def test_official_retry_route_then_local_timeout_has_only_fixed_classification(monkeypatch):
    sdk_setup(monkeypatch, finish="timeout")
    with pytest.raises(sdk.LocalProviderDeadlineExceeded) as caught:
        sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert caught.value.availability_issue == "WORKSPACE_ROUTING_UNAVAILABLE"
    trace = experts.invoke(profile(), {"allowed_refs": []}, lambda request: (_ for _ in ()).throw(caught.value))
    assert trace["availability_issue"] == "WORKSPACE_ROUTING_UNAVAILABLE"
    assert "private://" not in json.dumps(trace)


def test_retry_then_real_success_does_not_leak_issue_or_retry_text(monkeypatch):
    sdk_setup(monkeypatch)
    receipt = sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert receipt["status"] == "completed"
    assert "availability_issue" not in receipt
    assert "private://" not in json.dumps(receipt)


def test_other_turn_retry_does_not_contaminate_local_timeout(monkeypatch):
    sdk_setup(monkeypatch, finish="timeout", wrong_turn=True)
    with pytest.raises(sdk.LocalProviderDeadlineExceeded) as caught:
        sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert sdk.exception_availability(caught.value) == "LOCAL_TIMEOUT"


def test_retry_then_malformed_or_bad_request_is_not_availability(monkeypatch):
    sdk_setup(monkeypatch, malformed=True)
    with pytest.raises(ValueError) as caught:
        sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert sdk.exception_availability(caught.value) is None
    sdk_setup(monkeypatch, finish="bad_request")
    receipt = sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert "availability_issue" not in receipt
    assert "private://" not in json.dumps(receipt)


def test_old_failed_receipt_is_classified_without_rewriting_checkpoint(tmp_path):
    class Failure(Transport):
        def __call__(self, request):
            result = super().__call__(request)
            if "role=pre_trade_critic." in request["instructions"]:
                result.update(status="failed", provider_failure={"code": "httpConnectionFailed"})
            return result

    fake = Failure()
    owner, data, now, _ = graph(tmp_path, fake)
    journal = MemoryJournal()
    first = owner.run(data, now, journal, "same-request")
    assert first["evaluation_status"] == "NOT_EVALUATED"
    key, value = journal.entries["pre_trade_critic"]
    value.pop("availability_issue", None)
    before = json.dumps(value, sort_keys=True)
    second = owner.run(data, now, journal, "same-request")
    assert second["evaluation_status"] == "NOT_EVALUATED"
    assert "main_synthesize" not in second["traces"]
    assert second["traces"]["pre_trade_critic"]["availability_issue"] == "TRANSPORT_UNAVAILABLE"
    assert json.dumps(journal.entries["pre_trade_critic"][1], sort_keys=True) == before


def test_success_is_unchanged_even_with_unknown_optional_response_field():
    def successful(request):
        result = Transport(candidate=False)(request)
        result["availability_issue"] = "TRANSPORT_UNAVAILABLE"
        return result

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, successful)
    assert trace["status"] == "COMPLETED"
    assert "availability_issue" not in trace


def test_non_sdk_error_prose_never_implies_routing_failure():
    def fail(request):
        raise ValueError("workspace routing discovery timed out; private://do-not-save")

    trace = experts.invoke(profile(), {"allowed_refs": []}, fail)
    assert "availability_issue" not in trace
    assert "private://" not in json.dumps(trace)


def test_additional_details_exact_route_marker_never_retained():
    error = {
        "message": "generic SDK failure",
        "additionalDetails": "sampling_error=workspace routing discovery failed; private://never-persist",
        "codexErrorInfo": "other",
    }
    assert sdk.sdk_error_availability(error) == sdk.AvailabilityIssue.WORKSPACE_ROUTING_UNAVAILABLE.value


@pytest.mark.parametrize(
    "code",
    [
        "badRequest",
        "unauthorized",
        "contextWindowExceeded",
        "sandboxError",
        "usageLimitExceeded",
        "sessionBudgetExceeded",
        "cyberPolicy",
    ],
)
def test_terminal_configuration_policy_or_quota_overrides_prior_route_retry(code):
    error = {"codexErrorInfo": code, "message": "sampling_error=workspace routing discovery failed"}
    assert sdk.sdk_error_availability(error) is None
    response = {
        "status": "failed",
        "provider_failure": {"code": code},
        "availability_issue": "WORKSPACE_ROUTING_UNAVAILABLE",
    }
    assert sdk.receipt_availability(response) is None
    response["timeout_provenance"] = {"origin": "LOCAL_TRANSPORT_TIMER"}
    assert sdk.receipt_availability(response) == "LOCAL_TIMEOUT"


@pytest.mark.parametrize("bad", [[], {}, ["private://unknown"], {"unexpected": ["unknown"]}])
def test_bad_error_shapes_do_not_raise_while_handling_failure(bad):
    assert sdk.sdk_error_availability(bad) is None
    error = __import__("openai_codex.errors", fromlist=["JsonRpcError"]).JsonRpcError(-1, "unknown", bad)
    assert sdk.exception_availability(error) is None
    assert sdk.receipt_availability({"status": "failed", "provider_failure": bad, "availability_issue": bad}) is None


def test_graceful_local_timeout_preserves_more_specific_route_and_original_failure_code(monkeypatch):
    from test_mvp_r_002_capability_probe_contracts import _Dump

    _install_fake_sdk(monkeypatch, conflict=False)
    callbacks = []

    class Timer:
        def __init__(self, seconds, callback):
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            pass

    base = sdk.CodexClient

    class Client(base):
        calls = 0

        def next_turn_notification(self, turn):
            self.calls += 1
            if self.calls == 1:
                return SimpleNamespace(
                    method="error",
                    payload=_Dump(
                        {
                            "turnId": "turn",
                            "threadId": "thread",
                            "willRetry": True,
                            "error": {
                                "message": "generic",
                                "additionalDetails": "workspace routing discovery timed out",
                            },
                        }
                    ),
                )
            if self.calls == 2:
                callbacks[0]()
            return super().next_turn_notification(turn)

    monkeypatch.setattr(sdk, "CodexClient", Client)
    monkeypatch.setattr(sdk, "Timer", Timer)
    receipt = sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert receipt["availability_issue"] == "WORKSPACE_ROUTING_UNAVAILABLE"
    receipt.update(model=profile().model, reasoning_effort=profile().effort)
    trace = experts.invoke(profile(), {"allowed_refs": []}, lambda request: receipt)
    assert trace["availability_issue"] == "WORKSPACE_ROUTING_UNAVAILABLE"
    assert trace["failure_code"] == "LocalProviderDeadlineExceeded"
    assert trace["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"


def test_observed_route_cause_does_not_replace_existing_required_local_deadline_result(tmp_path):
    class RouteTimeout(Transport):
        def __call__(self, request):
            if "role=pre_trade_critic." in request["instructions"]:
                error = sdk.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
                error.availability_issue = "WORKSPACE_ROUTING_UNAVAILABLE"
                raise error
            return super().__call__(request)

    owner, data, now, _ = graph(tmp_path, RouteTimeout())
    result = owner.run(data, now, MemoryJournal(), "local-with-route-cause")
    assert result["failure_code"] == "REQUIRED_MODEL_LOCAL_DEADLINE"
    assert result["synthesis_dispatch"]["reason"] == "REQUIRED_MODEL_LOCAL_DEADLINE"
    assert result["evaluation_status"] == "NOT_EVALUATED"


@pytest.mark.parametrize(
    "code",
    [
        "badRequest",
        "unauthorized",
        "contextWindowExceeded",
        "sandboxError",
        "usageLimitExceeded",
        "sessionBudgetExceeded",
    ],
)
def test_official_terminal_non_availability_code_defeats_prior_retry(monkeypatch, code):
    sdk_setup(monkeypatch, finish="bad_request", terminal_code=code)
    response = sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert response["provider_failure"]["code"] == code
    assert "availability_issue" not in response
    assert sdk.receipt_availability(response) is None
    assert "private://" not in json.dumps(response)


def test_ordinary_required_validation_failure_keeps_existing_synthesis_path(tmp_path):
    class BadFormat(Transport):
        def __call__(self, request):
            response = super().__call__(request)
            if "role=pre_trade_critic." in request["instructions"]:
                response["final_texts"] = ["not valid JSON"]
            return response

    fake = BadFormat()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "bad-format")
    assert "availability_issue" not in result["traces"]["pre_trade_critic"]
    assert "evaluation_status" not in result
    assert "main_synthesize" in result["traces"]
    assert result["candidate_ready"] is False


def test_saved_specific_availability_is_not_overwritten_by_local_timeout(tmp_path):
    class RouteTimeout(Transport):
        def __call__(self, request):
            if "role=pre_trade_critic." in request["instructions"]:
                error = sdk.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
                error.availability_issue = "WORKSPACE_ROUTING_UNAVAILABLE"
                raise error
            return super().__call__(request)

    owner, data, now, _ = graph(tmp_path, RouteTimeout())
    journal = MemoryJournal()
    first = owner.run(data, now, journal, "same-specific-request")
    second = owner.run(data, now, journal, "same-specific-request")
    assert first["traces"]["pre_trade_critic"]["availability_issue"] == "WORKSPACE_ROUTING_UNAVAILABLE"
    assert second["traces"]["pre_trade_critic"]["availability_issue"] == "WORKSPACE_ROUTING_UNAVAILABLE"
    assert second["traces"]["pre_trade_critic"]["checkpoint_reused"] is True
    assert second["failure_code"] == "REQUIRED_MODEL_LOCAL_DEADLINE"


@pytest.mark.parametrize(
    "info", [{"httpConnectionFailed": []}, ["httpConnectionFailed"], {"httpConnectionFailed": {}, "badRequest": {}}]
)
def test_malformed_sdk_union_code_stays_unknown(info):
    error = {"codexErrorInfo": info, "message": "unknown"}
    assert sdk._bounded_provider_failure(error)["code"] == "NOT_EXPOSED"
    assert sdk.sdk_error_availability(error) is None


def test_retry_annotation_does_not_mutate_shared_sdk_exception_across_requests(monkeypatch):
    from test_mvp_r_002_capability_probe_contracts import _Dump

    _install_fake_sdk(monkeypatch, conflict=False)
    shared = TransportClosedError("synthetic shared SDK closure")
    base = sdk.CodexClient
    instances = []

    class Client(base):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            instances.append(self)
            self.round = len(instances)
            self.sent = False

        def next_turn_notification(self, turn):
            if self.round == 1 and not self.sent:
                self.sent = True
                return SimpleNamespace(
                    method="error",
                    payload=_Dump(
                        {
                            "threadId": "thread",
                            "turnId": "turn",
                            "willRetry": True,
                            "error": {"message": "workspace routing discovery failed"},
                        }
                    ),
                )
            raise shared

    monkeypatch.setattr(sdk, "CodexClient", Client)
    with pytest.raises(TransportClosedError) as first:
        sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert sdk.exception_availability(first.value) == "WORKSPACE_ROUTING_UNAVAILABLE"
    assert not hasattr(shared, "availability_issue")
    with pytest.raises(TransportClosedError) as second:
        sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert sdk.exception_availability(second.value) == "TRANSPORT_UNAVAILABLE"


@pytest.mark.parametrize("role", ["market_regime", "research"])
@pytest.mark.parametrize("issue", ["transport", "local_timeout"])
def test_scoped_optional_technical_gap_is_only_omitted_from_synthesis_view_and_next_round_recovers(
    tmp_path, role, issue
):
    class OptionalTechnical(Transport):
        unavailable = True

        def __call__(self, request):
            if self.unavailable and f"role={role}." in request["instructions"]:
                if issue == "local_timeout":
                    raise sdk.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
                raise TransportClosedError("synthetic optional transport failure")
            return super().__call__(request)

    fake = OptionalTechnical()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "optional-unavailable")
    payload = fake.inputs["main_synthesize"]
    assert role not in payload["background_research"]
    assert "required model turn unavailable" not in json.dumps(payload)
    assert "availability_issue" not in json.dumps(payload)
    assert result["background_research_outcome"][role]["gating"] is False
    assert result["traces"][role]["status"] == "DEFERRED"
    assert result["traces"][role]["availability_issue"] in sdk.AVAILABILITY_ISSUES
    audit = {item["task"]["task_key"]: item for item in result["fan_in"]["executions"]}
    assert role in audit
    assert all(item["task"]["task_key"] != role for item in payload["fan_in"]["executions"])
    assert result["candidate_ready"]
    fake.unavailable = False
    recovered = owner.run(data, now, MemoryJournal(), "optional-next-request")
    assert recovered["candidate_ready"]
    assert role in fake.inputs["main_synthesize"]["background_research"]
    assert recovered["traces"][role]["status"] == "COMPLETED"
    assert any(
        item["ref"]["artifact_kind"] == experts.KINDS[role]
        for item in fake.inputs["main_synthesize"]["expert_artifacts"].values()
    )


@pytest.mark.parametrize("role", ["market_regime", "research"])
def test_completed_optional_business_defer_remains_in_synthesis_input(tmp_path, role):
    fake = Transport(change={role: {"decision": "DEFER", "summary": "Synthetic business evidence remains incomplete"}})
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "optional-business-defer")
    assert result["traces"][role]["status"] == "COMPLETED"
    assert role in fake.inputs["main_synthesize"]["background_research"]
    assert fake.inputs["main_synthesize"]["background_research"][role]["status"] == "DEFERRED"
    assert result["background_research_outcome"][role]["summary"] == "Synthetic business evidence remains incomplete"


def test_non_candidate_optional_technical_status_keeps_original_model_view(tmp_path):
    class NonCandidateFailure(Transport):
        def __call__(self, request):
            if "role=market_regime." in request["instructions"]:
                raise TransportClosedError("synthetic optional")
            return super().__call__(request)

    fake = NonCandidateFailure(change={"main_select": {"decision": "NO_TRADE", "roles": ["market_regime"]}})
    owner, data, now, _ = graph(tmp_path, fake)
    owner.run(data, now, MemoryJournal(), "non-candidate-optional")
    assert "market_regime" in fake.inputs["main_synthesize"]["background_research"]


def test_optional_technical_omission_never_hides_strategy_data_gaps(tmp_path):
    class OptionalFailure(Transport):
        def __call__(self, request):
            if "role=market_regime." in request["instructions"]:
                raise TransportClosedError("synthetic optional")
            return super().__call__(request)

    fake = OptionalFailure()
    owner, data, now, _ = graph(tmp_path, fake)
    data["research_fields"]["quotes"]["sample_times"] = []
    result = owner.run(data, now, MemoryJournal(), "missing-strategy-data")
    payload = fake.inputs["main_synthesize"]
    assert payload["strategy_data_assessment"]["gaps"]
    assert payload["blocking"] is True
    assert result["candidate_ready"] is False


def test_unregistered_contract_optional_failure_keeps_original_model_view(tmp_path):
    class OptionalFailure(Transport):
        def __call__(self, request):
            if "role=market_regime." in request["instructions"]:
                raise TransportClosedError("synthetic optional")
            return super().__call__(request)

    fake = OptionalFailure()
    owner, data, now, _ = graph(tmp_path, fake, registered=False)
    result = owner.run(data, now, MemoryJournal(), "unregistered-contract")
    assert "market_regime" in fake.inputs["main_synthesize"]["background_research"]
    assert result["strategy_data_assessment"]["gaps"]
    assert result["candidate_ready"] is False


def test_optional_format_failure_keeps_existing_model_view(tmp_path):
    class OptionalFormat(Transport):
        def __call__(self, request):
            response = super().__call__(request)
            if "role=market_regime." in request["instructions"]:
                response["final_texts"] = ["invalid JSON"]
            return response

    fake = OptionalFormat()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "optional-format")
    assert "availability_issue" not in result["traces"]["market_regime"]
    assert "market_regime" in fake.inputs["main_synthesize"]["background_research"]


@pytest.mark.parametrize("code", ["unauthorized", "badRequest", "usageLimitExceeded", "contextWindowExceeded"])
@pytest.mark.parametrize("shape", ["direct", "codexErrorInfo", "code", "nested", "scalar"])
def test_terminal_rpc_configuration_error_overrides_prior_route_retry(monkeypatch, code, shape):
    from openai_codex.errors import JsonRpcError

    sdk_setup(monkeypatch)
    base = sdk.CodexClient
    data = {code: {}}
    if shape == "codexErrorInfo":
        data = {"codexErrorInfo": code}
    elif shape == "code":
        data = {"code": code}
    elif shape == "nested":
        data = {"error": {"data": {"codexErrorInfo": {code: {}}}}}
    elif shape == "scalar":
        data = code
    terminal = JsonRpcError(-32000, "synthetic terminal failure", data)

    class Client(base):
        def next_turn_notification(self, turn):
            if self.calls == 1:
                raise terminal
            return super().next_turn_notification(turn)

    monkeypatch.setattr(sdk, "CodexClient", Client)
    with pytest.raises(JsonRpcError) as caught:
        sdk.OfficialCodexAppServerTransport()(_official_payload())
    assert sdk.exception_availability(caught.value) is None
    assert not hasattr(terminal, "availability_issue")


@pytest.mark.parametrize(
    "change,code",
    [
        ({"reasoning_effort": "high"}, "PROVIDER_PROFILE_MISMATCH"),
        ({"reasoning_effort_error": "EFFORT_METADATA_CONFLICT"}, "PROVIDER_PROFILE_MISMATCH"),
        ({"model": "other-model"}, "PROVIDER_PROFILE_MISMATCH"),
        ({"model_provider": "other-provider"}, "PROVIDER_PROFILE_MISMATCH"),
        ({"reroutes": [{"model": "other"}]}, "PROVIDER_POLICY_VIOLATION"),
        ({"dynamic_calls": [{"name": "not-allowed"}]}, "PROVIDER_POLICY_VIOLATION"),
        ({"server_requests": ["not-allowed"]}, "PROVIDER_POLICY_VIOLATION"),
    ],
)
def test_failed_receipt_profile_policy_conflict_is_validation_not_availability(change, code):
    def fail(request):
        response = Transport()(request)
        response.update(status="failed", provider_failure={"code": "httpConnectionFailed"}, **change)
        return response

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, fail)
    assert trace["failure_code"] == "ValueError"
    assert trace["validation_failure"]["code"] == code
    assert "availability_issue" not in trace


def test_missing_effort_failure_is_not_given_a_synthetic_profile_validation_error():
    def fail(request):
        response = Transport()(request)
        response.pop("reasoning_effort")
        response.update(status="failed", provider_failure={"code": "httpConnectionFailed"})
        return response

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, fail)
    assert trace["availability_issue"] == "TRANSPORT_UNAVAILABLE"
    assert "validation_failure" not in trace


@pytest.mark.parametrize("kind", ["ServerBusyError", "RetryLimitExceededError", "InternalRpcError"])
def test_typed_rpc_quota_beats_old_retry_annotation_without_mutating_exception(kind):
    from openai_codex import errors

    error = getattr(errors, kind)(
        -32000, "synthetic typed failure", {"error": {"codexErrorInfo": "usageLimitExceeded"}}
    )
    error.availability_issue = "WORKSPACE_ROUTING_UNAVAILABLE"
    assert sdk.exception_availability(error) is None
    assert error.availability_issue == "WORKSPACE_ROUTING_UNAVAILABLE"


@pytest.mark.parametrize(
    "change",
    [
        {"reasoning_effort": "high"},
        {"reasoning_effort_error": "EFFORT_METADATA_CONFLICT"},
        {"model": "other-model"},
        {"server_requests": ["forbidden"]},
        {"provider_failure": {"code": "unauthorized"}},
        {"provider_failure": {"code": "badRequest"}},
        {"provider_failure": {"code": "usageLimitExceeded"}},
    ],
)
@pytest.mark.parametrize("has_validation", [False, True])
def test_checkpoint_explicit_conflict_matches_fresh_receipt_without_rewriting_journal(tmp_path, change, has_validation):
    class FailedReceipt(Transport):
        def __call__(self, request):
            receipt = super().__call__(request)
            if "role=pre_trade_critic." in request["instructions"]:
                receipt.update(status="failed", provider_failure={"code": "httpConnectionFailed"})
                receipt.update(change)
            return receipt

    fake = FailedReceipt()
    owner, data, now, _ = graph(tmp_path, fake)
    journal = MemoryJournal()
    first = owner.run(data, now, journal, "c2-same-request")
    request_hash, stored = journal.entries["pre_trade_critic"]
    if not has_validation:
        stored.pop("validation_failure", None)
    stored["availability_issue"] = "WORKSPACE_ROUTING_UNAVAILABLE"
    stored["timeout_classification"] = "LOCAL_TRANSPORT_TIMER"
    before = json.dumps(journal.entries, sort_keys=True)
    second = owner.run(data, now, journal, "c2-same-request")
    trace = second["traces"]["pre_trade_critic"]
    assert "availability_issue" not in trace
    assert trace["failure_code"] == first["traces"]["pre_trade_critic"]["failure_code"]
    assert trace.get("validation_failure") == first["traces"]["pre_trade_critic"].get("validation_failure")
    assert second.get("evaluation_status") == first.get("evaluation_status")
    assert second.get("synthesis_dispatch") == first.get("synthesis_dispatch")
    assert json.dumps(journal.entries, sort_keys=True) == before


@pytest.mark.parametrize("missing", ["reasoning_effort", "model", "reroutes"])
def test_checkpoint_missing_identity_fields_does_not_invent_validation_codes(tmp_path, missing):
    class FailedReceipt(Transport):
        def __call__(self, request):
            receipt = super().__call__(request)
            if "role=pre_trade_critic." in request["instructions"]:
                receipt.update(status="failed", provider_failure={"code": "httpConnectionFailed"})
                receipt.pop(missing)
            return receipt

    owner, data, now, _ = graph(tmp_path, FailedReceipt())
    journal = MemoryJournal()
    first = owner.run(data, now, journal, "c2-missing-field")
    _, stored = journal.entries["pre_trade_critic"]
    stored.pop("availability_issue", None)
    stored.pop("validation_failure", None)
    before = json.dumps(journal.entries, sort_keys=True)
    second = owner.run(data, now, journal, "c2-missing-field")
    trace = second["traces"]["pre_trade_critic"]
    assert "validation_failure" not in trace
    assert trace.get("availability_issue") == first["traces"]["pre_trade_critic"].get("availability_issue")
    assert json.dumps(journal.entries, sort_keys=True) == before


def test_checkpoint_optional_profile_conflict_remains_visible_to_synthesis(tmp_path):
    class OptionalConflict(Transport):
        def __call__(self, request):
            receipt = super().__call__(request)
            if "role=market_regime." in request["instructions"]:
                receipt.update(
                    status="failed", reasoning_effort="high", provider_failure={"code": "httpConnectionFailed"}
                )
            return receipt

    fake = OptionalConflict()
    owner, data, now, _ = graph(tmp_path, fake)
    journal = MemoryJournal()
    first = owner.run(data, now, journal, "c2-optional-profile")
    _, stored = journal.entries["market_regime"]
    stored.pop("validation_failure", None)
    stored["availability_issue"] = "WORKSPACE_ROUTING_UNAVAILABLE"
    stored["timeout_classification"] = "LOCAL_TRANSPORT_TIMER"
    before = json.dumps(journal.entries, sort_keys=True)
    second = owner.run(data, now, journal, "c2-optional-profile")
    assert (
        second["traces"]["market_regime"]["validation_failure"]
        == first["traces"]["market_regime"]["validation_failure"]
    )
    assert "availability_issue" not in second["traces"]["market_regime"]
    assert "market_regime" in fake.inputs["main_synthesize"]["background_research"]
    assert json.dumps(journal.entries, sort_keys=True) == before


def test_checkpoint_json_validation_is_never_reclassified_from_stale_timer(tmp_path):
    class BadJson(Transport):
        def __call__(self, request):
            receipt = super().__call__(request)
            if "role=pre_trade_critic." in request["instructions"]:
                receipt["final_texts"] = ["invalid JSON"]
            return receipt

    owner, data, now, _ = graph(tmp_path, BadJson())
    journal = MemoryJournal()
    first = owner.run(data, now, journal, "c2-json-validation")
    _, stored = journal.entries["pre_trade_critic"]
    stored["availability_issue"] = "LOCAL_TIMEOUT"
    stored["timeout_classification"] = "LOCAL_TRANSPORT_TIMER"
    before = json.dumps(journal.entries, sort_keys=True)
    second = owner.run(data, now, journal, "c2-json-validation")
    assert "availability_issue" not in second["traces"]["pre_trade_critic"]
    assert second["traces"]["pre_trade_critic"]["failure_code"] == "JSONDecodeError"
    assert second.get("evaluation_status") == first.get("evaluation_status")
    assert json.dumps(journal.entries, sort_keys=True) == before


@pytest.mark.parametrize("code", ["unauthorized", "badRequest", "usageLimitExceeded", "contextWindowExceeded"])
def test_explicit_rejected_request_is_tagged_without_changing_original_failure(code):
    def rejected(request):
        receipt = Transport()(request)
        receipt.update(status="failed", provider_failure={"code": code})
        return receipt

    trace = experts.invoke(profile(), {"allowed_refs": ["a" * 64]}, rejected)
    assert trace["validation_failure"]["code"] == "PROVIDER_REQUEST_REJECTED"
    assert trace["failure_code"] == "ValueError"
    assert "availability_issue" not in trace
