"""Empty-contract provider catalogs are qualified separately from dynamic tools."""

import json
from types import SimpleNamespace

import pytest
from openai_codex import CodexError

from futures_agent_os.adapters import codex_app_server as transport
from futures_agent_os.adapters import provider_environment as env
from test_mvp_r_002_capability_probe_contracts import _Dump, _install_fake_sdk, _official_payload


def _opted_in_payload():
    return {**_official_payload(), "expected_provider_environment": env.empty_tool_environment_binding()}


def test_policy_names_only_and_inventory_changes_identity(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    before = env.empty_tool_environment_binding()
    config = tmp_path / "config.toml"
    config.write_text('[mcp_servers.safe-name]\ncommand="secret-command"\n')
    after = env.empty_tool_environment_binding()
    assert after != before
    serialized = json.dumps(after)
    assert "secret-command" not in serialized
    assert "mcp_servers.safe-name.enabled=false" in env.empty_tool_config_overrides()
    assert config.read_text() == '[mcp_servers.safe-name]\ncommand="secret-command"\n'
    config.write_text('[mcp_servers."unsafe.name"]\ncommand="secret-command"\n')
    with pytest.raises(CodexError, match="key is unsupported"):
        env.empty_tool_config_overrides()


@pytest.mark.parametrize("failure", ["ignored_flag", "enabled_mcp", "unexpected_mcp"])
def test_effective_policy_mismatch_rejects_before_thread_and_turn(monkeypatch, tmp_path, failure):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    _install_fake_sdk(monkeypatch, conflict=False)
    installed = transport.CodexClient

    class BadClient(installed):
        def request(self, *args, **kwargs):
            response = super().request(*args, **kwargs)
            config = response.config.model_dump()
            if failure == "ignored_flag":
                config["features"]["shell_tool"] = True
            else:
                config["mcp_servers"] = {"inherited": {"enabled": failure == "enabled_mcp"}}
            return SimpleNamespace(config=_Dump(config))

        def thread_start(self, params):
            pytest.fail("must reject before thread creation")

    monkeypatch.setattr(transport, "CodexClient", BadClient)
    with pytest.raises(CodexError, match="Provider environment"):
        transport.OfficialCodexAppServerTransport()(_opted_in_payload())


def test_empty_policy_roundtrip_receipt_and_nonempty_tools_unchanged(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    _install_fake_sdk(monkeypatch, conflict=False)
    installed = transport.CodexClient
    configs = []

    class CapturingClient(installed):
        def __init__(self, config, **kwargs):
            configs.append(config)
            super().__init__(config, **kwargs)

    monkeypatch.setattr(transport, "CodexClient", CapturingClient)
    result = transport.OfficialCodexAppServerTransport()(_opted_in_payload())
    assert result["provider_environment"]["sha256"] == env.empty_tool_environment_binding()["sha256"]
    assert result["provider_environment"]["verification"] == "MATCHED_BEFORE_THREAD_START"
    assert "skills.max_context_tokens=1" in configs[0].config_overrides
    assert not any("unified_exec=" in x for x in configs[0].config_overrides)

    _install_fake_sdk(monkeypatch, conflict=False)
    installed = transport.CodexClient

    class DynamicClient(installed):
        def __init__(self, config, **kwargs):
            assert config.config_overrides == ('model_reasoning_effort="medium"',)
            super().__init__(config, **kwargs)

        def request(self, *args, **kwargs):
            pytest.fail("legacy dynamic tools must not use empty-tool policy")

        def thread_start(self, params):
            assert params["dynamicTools"][0]["name"] == "research"
            return super().thread_start(params)

    monkeypatch.setattr(transport, "CodexClient", DynamicClient)
    request = _official_payload()
    request["tools"] = ({"name": "research", "inputSchema": {"type": "object"}},)
    assert "provider_environment" not in transport.OfficialCodexAppServerTransport()(request)


def test_profile_request_cannot_claim_old_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    request = _official_payload()
    request["expected_provider_environment"] = {"policy": "old"}
    with pytest.raises(CodexError, match="differs from requested profile"):
        transport.OfficialCodexAppServerTransport()(request)


def test_role_profiles_bind_environment_and_change_old_toolset(monkeypatch, tmp_path):
    from futures_agent_os.agent_orchestration import arch_experts, arch_full_phase

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    for module, cls, role in (
        (arch_experts, arch_experts.ExpertProfile, "main_select"),
        (arch_full_phase, arch_full_phase.FullPhaseProfile, "main_full_plan"),
    ):
        monkeypatch.setattr(module, "runner_identity", lambda _: {})
        # Choose the registered role from the module so schema identity is real.
        role = next(iter(module.MISSIONS if module is arch_experts else module.ROLES))
        profile = (
            cls(role, "test-profile", 1, "gpt-6.1-sol", "low", "/test/runner")
            if module is arch_experts
            else cls(role=role, runner_binary="/test/runner")
        )
        payload = profile.payload()
        assert payload["provider_environment"] == env.empty_tool_environment_binding()
        assert payload["toolset_sha256"] != module.digest([])
        old = dict(payload)
        old.pop("provider_environment")
        old["toolset_sha256"] = module.digest([])
        assert module.digest(old) != module.digest(payload)


def test_old_expert_qualification_cannot_replay_after_environment_binding(monkeypatch, tmp_path):
    from datetime import UTC, datetime, timedelta
    from dataclasses import asdict
    from futures_agent_os.agent_orchestration import arch_experts as expert

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(expert, "runner_identity", lambda _: {})
    role = next(iter(expert.MISSIONS))
    profile = expert.ExpertProfile(role, "test", 1, "gpt-6.1-sol", "low", "/test/runner")
    old = profile.payload()
    old.pop("provider_environment")
    old["toolset_binding"] = f"{expert.VERSION}.empty"
    old["toolset_sha256"] = expert.digest([])
    old_hash = expert.digest(old)
    now = datetime.now(UTC)
    root = {
        "activation": {
            "mode": "SHADOW",
            "account_id": "a",
            "decision_scope": "s",
            "active_from": (now - timedelta(hours=1)).isoformat(),
            "active_until": (now + timedelta(hours=1)).isoformat(),
            "profiles_sha256": expert.digest({role: old_hash}),
        },
        "profiles": {
            role: {
                "config": asdict(profile),
                "qualification": {
                    "status": "COMPLETED",
                    "profile_sha256": old_hash,
                },
            }
        },
    }
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(root))
    with pytest.raises(expert.RuntimeBindingError, match="EXPERT_QUALIFICATION_CHANGED"):
        expert.ExpertRegistry(path).resolve(role, {"account_id": "a", "decision_scope": "s"}, now)


def test_legacy_empty_request_keeps_original_transport_without_policy(monkeypatch):
    _install_fake_sdk(monkeypatch, conflict=False)
    installed = transport.CodexClient

    class LegacyClient(installed):
        def __init__(self, config, **kwargs):
            assert config.config_overrides == ('model_reasoning_effort="medium"',)
            super().__init__(config, **kwargs)

        def request(self, *args, **kwargs):
            pytest.fail("legacy empty calls must not read or apply new policy")

        def thread_start(self, params):
            assert params["dynamicTools"] == []
            assert params["config"] == {"mcp_servers": {}}
            return super().thread_start(params)

    monkeypatch.setattr(transport, "CodexClient", LegacyClient)
    monkeypatch.setattr(transport, "empty_tool_environment_binding", lambda: pytest.fail("legacy reads policy"))
    request = _official_payload()
    original = dict(request)
    assert "provider_environment" not in transport.OfficialCodexAppServerTransport()(request)
    assert request == original


def test_nonempty_tools_cannot_opt_into_empty_environment(monkeypatch):
    request = _opted_in_payload()
    request["tools"] = ({"name": "research"},)
    monkeypatch.setattr(transport, "CodexClient", lambda *a, **kw: pytest.fail("SDK must not start"))
    with pytest.raises(CodexError, match="empty tool contract"):
        transport.OfficialCodexAppServerTransport()(request)


def test_generic_workload_request_has_no_environment_binding():
    from futures_agent_os.research_experiment.mvp_r_003.model_workloads import (
        MvpR003ModelWorkloads,
        StructuredModelConfig,
    )
    from test_arch_008_research_proposals import native_transport

    seen = []
    workload = MvpR003ModelWorkloads(native_transport({}, seen))
    workload._invoke("legacy", "instructions", {}, {}, StructuredModelConfig("gpt-6.1-sol", "low"))
    assert set(seen[0]) == {
        "model",
        "effort",
        "instructions",
        "developer_instructions",
        "input",
        "tools",
        "output_schema",
        "timeout_seconds",
        "max_output_tokens",
    }


def test_all_fourteen_role_requests_bind_their_profile_environment(monkeypatch, tmp_path):
    from futures_agent_os.agent_orchestration import arch_experts, arch_full_phase

    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    seen = []

    def capture(request):
        seen.append(request)
        raise RuntimeError("stop before provider")

    for module, roles in ((arch_experts, arch_experts.MISSIONS), (arch_full_phase, arch_full_phase.ROLES)):
        monkeypatch.setattr(module, "runner_identity", lambda _: {})
        for role in roles:
            profile = (
                module.ExpertProfile(role, "test", 1, "gpt-6.1-sol", "low", "/test/runner")
                if module is arch_experts
                else module.FullPhaseProfile(role, "/test/runner")
            )
            trace = module.invoke(profile, {}, capture)
            assert seen[-1]["expected_provider_environment"] == trace["profile"]["provider_environment"]
            assert seen[-1]["tools"] == ()
    assert len(seen) == 14
