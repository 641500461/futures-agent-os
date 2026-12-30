"""Deterministic local timer causality, no real wait/SDK process/provider calls."""

from openai_codex.errors import TransportClosedError
import pytest
from futures_agent_os.adapters import codex_app_server as transport
from futures_agent_os.agent_orchestration.arch_experts import ExpertProfile, invoke
from test_mvp_r_002_capability_probe_contracts import _install_fake_sdk, _official_payload


@pytest.mark.parametrize("close_also_raises", [False, True])
def test_local_timer_closure_is_timeout_and_cleanup_cannot_erase_origin(monkeypatch, close_also_raises):
    _install_fake_sdk(monkeypatch, conflict=False)
    callbacks = []

    class Timer:
        def __init__(self, seconds, callback):
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            pass

    installed = transport.CodexClient

    class Client(installed):
        def next_turn_notification(self, turn):
            callbacks[0]()
            raise TransportClosedError("local test closure")

        def close(self):
            if close_also_raises:
                raise TransportClosedError("cleanup closure")

    monkeypatch.setattr(transport, "Timer", Timer)
    monkeypatch.setattr(transport, "CodexClient", Client)
    with pytest.raises(TimeoutError) as caught:
        transport.OfficialCodexAppServerTransport()(_official_payload())
    assert caught.value.timeout_origin == "LOCAL_TRANSPORT_TIMER"
    assert caught.value.original_error_type == "TransportClosedError"
    assert caught.value.wait_stage == "turn_notification"


def test_early_real_transport_failure_keeps_its_type(monkeypatch):
    _install_fake_sdk(monkeypatch, conflict=False)
    installed = transport.CodexClient

    class Client(installed):
        def next_turn_notification(self, turn):
            raise TransportClosedError("early test failure")

    monkeypatch.setattr(transport, "CodexClient", Client)
    with pytest.raises(TransportClosedError):
        transport.OfficialCodexAppServerTransport()(_official_payload())


def test_invoke_records_observed_local_timer_origin_and_unknown_usage():
    error = transport.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")

    def fail(request):
        raise error

    profile = ExpertProfile("strategy", "deadline-fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", timeout_seconds=60)
    trace = invoke(profile, {"allowed_refs": []}, fail)
    assert trace["failure_code"] == "LocalProviderDeadlineExceeded"
    assert trace["deadline_exceeded"] is True
    assert trace["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"
    assert trace["timeout_provenance"] == {
        "origin": "LOCAL_TRANSPORT_TIMER",
        "wait_stage": "turn_notification",
        "original_error_type": "TransportClosedError",
    }
    assert "provider_receipt" not in trace


@pytest.mark.parametrize("role", ["strategy", "pre_trade_critic", "portfolio", "risk_analyst"])
def test_required_local_deadline_defers_without_invalid_final_synthesis(tmp_path, role):
    from test_arch_008_strategy_data_graph import graph
    from test_arch_003_experts import Transport, MemoryJournal

    class LocalTimeout(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise transport.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
            return super().__call__(request)

    fake = LocalTimeout()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "required-local-deadline")
    assert result["failure_code"] == "REQUIRED_MODEL_LOCAL_DEADLINE"
    assert not result["candidate_ready"]
    assert result["synthesis_dispatch"]["status"] == "NOT_INVOKED"
    assert result["synthesis_dispatch"]["required_roles"] == [role]
    assert "main_synthesize" not in result["traces"]
    assert "main_synthesize" not in fake.calls
    assert result["traces"][role]["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"
    assert "provider_receipt" not in result["traces"][role]
    assert role in result["usage"]["unknown_usage_receipts"]


@pytest.mark.parametrize("role", ["market_regime", "research"])
def test_optional_background_local_deadline_never_gates_synthesis(tmp_path, role):
    from test_arch_008_strategy_data_graph import graph
    from test_arch_003_experts import Transport, MemoryJournal

    class LocalTimeout(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise transport.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
            return super().__call__(request)

    fake = LocalTimeout()
    owner, data, now, _ = graph(tmp_path, fake)
    result = owner.run(data, now, MemoryJournal(), "optional-local-deadline")
    assert result["candidate_ready"], result
    assert "synthesis_dispatch" not in result
    assert "main_synthesize" in fake.calls
    assert result["background_research_outcome"][role]["gating"] is False
    assert result["traces"][role]["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"


def test_early_real_transport_error_is_not_relabeled_as_local_timer():
    def fail(request):
        raise TransportClosedError("real early failure")

    profile = ExpertProfile("strategy", "deadline-fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", timeout_seconds=60)
    trace = invoke(profile, {"allowed_refs": []}, fail)
    assert trace["failure_code"] == "TransportClosedError"
    assert trace["timeout_classification"] == "PROVIDER_ERROR"
    assert trace["deadline_exceeded"] is False
    assert "timeout_provenance" not in trace


def test_graceful_timeout_receipt_keeps_observed_usage_and_explicit_local_origin(monkeypatch):
    _install_fake_sdk(monkeypatch, conflict=False, timeout=True)
    response = transport.OfficialCodexAppServerTransport()(_official_payload())
    assert response["timed_out"] is True
    assert response["timeout_provenance"]["origin"] == "LOCAL_TRANSPORT_TIMER"
    profile = ExpertProfile("strategy", "deadline-fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", timeout_seconds=60)
    trace = invoke(profile, {"allowed_refs": []}, lambda request: response)
    assert trace["timeout_classification"] == "LOCAL_TRANSPORT_TIMER"
    assert trace["failure_code"] == "LocalProviderDeadlineExceeded"
    assert trace["provider_receipt"]["usage"] == response["usage"]


@pytest.mark.parametrize("outcome", ["success", "transport_error"])
def test_cleanup_and_late_timer_preserve_finalized_outcome(monkeypatch, outcome):
    _install_fake_sdk(monkeypatch, conflict=False)
    callbacks = []
    installed = transport.CodexClient
    closes = []

    class Timer:
        def __init__(self, seconds, callback):
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            # A callback already ready to run can race with Timer.cancel().
            callbacks[0]()

    class Client(installed):
        def next_turn_notification(self, turn):
            if outcome == "transport_error":
                raise TransportClosedError("primary failure")
            return super().next_turn_notification(turn)

        def close(self):
            closes.append(1)
            raise RuntimeError("cleanup failure")

    monkeypatch.setattr(transport, "Timer", Timer)
    monkeypatch.setattr(transport, "CodexClient", Client)
    if outcome == "transport_error":
        with pytest.raises(TransportClosedError, match="primary failure"):
            transport.OfficialCodexAppServerTransport()(_official_payload())
    else:
        response = transport.OfficialCodexAppServerTransport()(_official_payload())
        assert response["status"] == "completed"
        assert response["timed_out"] is False
        assert "timeout_provenance" not in response
    assert len(closes) == 1  # Late timer never closes the finalized invocation.


def test_elapsed_only_failure_is_inference_and_never_observed_local_timer(monkeypatch):
    from datetime import UTC, datetime, timedelta
    from futures_agent_os.agent_orchestration import arch_experts

    started = datetime.now(UTC)

    class Clock:
        calls = 0

        @classmethod
        def now(cls, tz):
            cls.calls += 1
            return started if cls.calls == 1 else started + timedelta(seconds=61)

    monkeypatch.setattr(arch_experts, "datetime", Clock)
    profile = ExpertProfile("strategy", "deadline-fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", timeout_seconds=60)

    def fail(request):
        raise TransportClosedError("cause was not observed")

    trace = invoke(profile, {"allowed_refs": []}, fail)
    assert trace["failure_code"] == "TransportClosedError"
    assert trace["timeout_classification"] == "ELAPSED_DEADLINE_INFERENCE"
    assert "timeout_provenance" not in trace
    assert "provider_receipt" not in trace


@pytest.mark.parametrize("role", ["market_regime", "research", "execution_advisor"])
def test_policy_required_background_or_advisor_local_deadline_blocks_without_synthesis(tmp_path, role):
    from test_arch_008_strategy_data_graph import graph
    from test_arch_003_experts import Transport, MemoryJournal

    class LocalTimeout(Transport):
        def __call__(self, request):
            if f"role={role}." in request["instructions"]:
                raise transport.LocalProviderDeadlineExceeded("turn_notification", "TransportClosedError")
            return super().__call__(request)

    fake = LocalTimeout()
    owner, data, now, _ = graph(
        tmp_path, fake, requires_research=role == "research", requires_regime=role == "market_regime"
    )
    if role == "execution_advisor":
        from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator

        policy = {**owner.execution_policy, "mode": "ADVISOR_REQUIRED", "registered_algorithms": ["market", "limit"]}
        owner = ExpertShadowCoordinator(owner.registry, fake, None, policy)
    result = owner.run(data, now, MemoryJournal(), "policy-required-local-deadline")
    assert result["decision"] == "DEFER"
    assert result["failure_code"] == "REQUIRED_MODEL_LOCAL_DEADLINE"
    assert result["synthesis_dispatch"]["required_roles"] == [role]
    assert "main_synthesize" not in fake.calls
