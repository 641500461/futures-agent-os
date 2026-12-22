"""Offline reproductions of field qualification failures; no provider or business writes."""

from datetime import UTC, datetime
import subprocess


from futures_agent_os.agent_orchestration import arch_experts as experts
from test_arch_003_experts import MemoryJournal, Transport, coordinator, snapshot


def test_version_probe_transient_timeout_retries_before_provider(monkeypatch):
    original = subprocess.check_output
    calls = []

    def probe(*args, **kwargs):
        calls.append(args)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args[0], 2)
        return original(*args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", probe)
    payload = experts.ExpertProfile("main_select", "fixture", 1, "gpt-6.1-sol", "low", "/bin/echo").payload()
    assert payload["runner_version"]
    assert len(calls) == 2


def test_persistent_probe_failure_has_sanitized_stage_and_no_provider(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(["secret-command-must-not-be-recorded"], 2)

    monkeypatch.setattr(subprocess, "check_output", timeout)
    result = owner.run(snapshot(now), now, MemoryJournal(), "run")
    assert result["failure_code"] == "RUNNER_VERSION_PROBE_TIMEOUT"
    assert result["failure_context"] == {"stage": "QUALIFICATION_RESOLVE", "role": "main_select"}
    assert result["traces"] == {} and transport.calls == []
    assert "secret-command" not in str(result)


def test_version_drift_before_first_turn_is_exact_binding_failure(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "different version")
    result = owner.run(snapshot(now), now, MemoryJournal(), "run")
    assert result["failure_code"] == "EXPERT_QUALIFICATION_CHANGED"
    assert result["failure_context"] == {"stage": "QUALIFICATION_RESOLVE", "role": "main_select"}
    assert result["candidate_ready"] is False and transport.calls == []


def test_drift_between_main_and_specialist_preserves_primary_cause(tmp_path, monkeypatch):
    now = datetime.now(UTC)
    transport = Transport(roles=["market_regime"], candidate=False)
    owner = coordinator(tmp_path, now, transport)
    original = transport.__call__

    def changed(request):
        result = original(request)
        monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "changed after Main")
        return result

    owner.transport = changed
    result = owner.run(snapshot(now), now, MemoryJournal(), "run")
    assert result["failure_code"] == "EXPERT_QUALIFICATION_CHANGED"
    assert result["failure_context"] == {"stage": "QUALIFICATION_RESOLVE", "role": "market_regime"}
    assert result["binding_validation"] == "CHANGED_OR_UNAVAILABLE"
    assert transport.calls == ["main_select"]
    assert result["candidate_ready"] is False


def test_runner_effective_binary_is_bound_even_when_wrapper_and_version_unchanged(tmp_path):
    from futures_agent_os.agent_orchestration.runner_identity import runner_identity

    binary = tmp_path / "runner"
    binary.write_text("#!/bin/sh\nprintf 'same-version\\n'\n")
    binary.chmod(0o700)
    first = runner_identity(str(binary))
    binary.write_text("#!/bin/sh\n# changed implementation\nprintf 'same-version\\n'\n")
    second = runner_identity(str(binary))
    assert first["runner_version"] == second["runner_version"]
    assert first["runner_executable_sha256"] != second["runner_executable_sha256"]


def test_known_launcher_binds_delegated_bytes_when_version_is_unchanged(tmp_path, monkeypatch):
    from futures_agent_os.agent_orchestration import runner_identity as identity
    import hashlib

    launcher = tmp_path / "bin" / "codex"
    target = tmp_path / "CodexCLI.app" / "Contents" / "MacOS" / "codex"
    launcher.parent.mkdir()
    target.parent.mkdir(parents=True)
    launcher.write_text("fixture launcher")
    target.write_text("implementation one")
    monkeypatch.setattr(identity, "_CHATGPT_LAUNCHER_SHA256", hashlib.sha256(launcher.read_bytes()).hexdigest())
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **k: "same version")
    before = identity.runner_identity(str(launcher))
    target.write_text("implementation two")
    after = identity.runner_identity(str(launcher))
    assert before["runner_binary_sha256"] == after["runner_binary_sha256"]
    assert before["runner_version"] == after["runner_version"]
    assert before["runner_executable_sha256"] != after["runner_executable_sha256"]


def test_update_during_probe_fails_closed(tmp_path, monkeypatch):
    from futures_agent_os.agent_orchestration.runner_identity import runner_identity, RuntimeBindingError
    import pytest

    binary = tmp_path / "runner"
    binary.write_text("old")

    def updating(*args, **kwargs):
        binary.write_text("new")
        return "new version"

    monkeypatch.setattr(subprocess, "check_output", updating)
    with pytest.raises(RuntimeBindingError, match="RUNNER_CHANGED_DURING_PROBE"):
        runner_identity(str(binary))


def test_full_phase_uses_same_effective_runner_binding():
    from futures_agent_os.agent_orchestration.arch_full_phase import FullPhaseProfile

    payload = FullPhaseProfile("strategy_plan", "/bin/echo").payload()
    assert payload["runner_executable_sha256"] == payload["runner_binary_sha256"]
    assert payload["runner_executable_path"]


def test_pinned_direct_executable_is_stable_after_origin_update(tmp_path):
    from futures_agent_os.agent_orchestration.runner_identity import runner_identity
    import shutil

    origin = tmp_path / "origin"
    pinned = tmp_path / "pinned" / "codex"
    origin.write_text("#!/bin/sh\nprintf 'original-version\\n'\n")
    origin.chmod(0o700)
    pinned.parent.mkdir()
    shutil.copy2(origin, pinned)
    before = runner_identity(str(pinned))
    origin.write_text("#!/bin/sh\nprintf 'updated-origin\\n'\n")
    assert runner_identity(str(pinned)) == before
    assert runner_identity(str(origin))["runner_executable_sha256"] != before["runner_executable_sha256"]
