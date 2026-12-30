"""Independent fixture probes; never invokes a real SDK process or model."""

from openai_codex.errors import TransportClosedError
import pytest
from futures_agent_os.adapters import codex_app_server as transport
from test_mvp_r_002_capability_probe_contracts import _install_fake_sdk, _official_payload


@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_successful_receipt_and_late_callback_keep_success(monkeypatch, cleanup_fails):
    _install_fake_sdk(monkeypatch, conflict=False)
    calls = []
    close_calls = []

    class Timer:
        def __init__(self, seconds, callback):
            calls.append(callback)

        def start(self):
            pass

        def cancel(self):
            calls[0]()  # emulate callback already scheduled when cancel arrives

    parent = transport.CodexClient

    class Client(parent):
        def close(self):
            close_calls.append(True)
            if cleanup_fails:
                raise TransportClosedError("cleanup-only")

    monkeypatch.setattr(transport, "Timer", Timer)
    monkeypatch.setattr(transport, "CodexClient", Client)
    receipt = transport.OfficialCodexAppServerTransport()(_official_payload())
    assert receipt["status"] == "completed" and receipt["timed_out"] is False
    assert "timeout_provenance" not in receipt
    assert receipt["usage"]["totalTokens"] == 20
    assert len(close_calls) == 1


def test_primary_transport_error_survives_cleanup_and_late_timer(monkeypatch):
    _install_fake_sdk(monkeypatch, conflict=False)
    callbacks = []

    class Timer:
        def __init__(self, seconds, callback):
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            callbacks[0]()

    parent = transport.CodexClient

    class Client(parent):
        def next_turn_notification(self, turn):
            raise TransportClosedError("original-provider-disconnect")

        def close(self):
            raise RuntimeError("secondary-cleanup")

    monkeypatch.setattr(transport, "Timer", Timer)
    monkeypatch.setattr(transport, "CodexClient", Client)
    with pytest.raises(TransportClosedError, match="original-provider-disconnect"):
        transport.OfficialCodexAppServerTransport()(_official_payload())


@pytest.mark.parametrize("stage", ["start", "initialize", "thread_start", "turn_start", "next_turn_notification"])
def test_each_blocked_sdk_stage_records_local_timer_without_provider_claim(monkeypatch, stage):
    _install_fake_sdk(monkeypatch, conflict=False)
    callbacks = []

    class Timer:
        def __init__(self, seconds, callback):
            callbacks.append(callback)

        def start(self):
            pass

        def cancel(self):
            pass

    parent = transport.CodexClient

    class Client(parent):
        pass

    def timeout(*args, **kwargs):
        callbacks[0]()
        raise TransportClosedError("timer-close-woke-wait")

    setattr(Client, stage, timeout)
    monkeypatch.setattr(transport, "Timer", Timer)
    monkeypatch.setattr(transport, "CodexClient", Client)
    with pytest.raises(transport.LocalProviderDeadlineExceeded) as caught:
        transport.OfficialCodexAppServerTransport()(_official_payload())
    assert caught.value.timeout_origin == "LOCAL_TRANSPORT_TIMER"
    assert caught.value.original_error_type == "TransportClosedError"
