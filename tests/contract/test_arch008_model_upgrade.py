"""Explicit current model qualification preserves historical role identities."""

from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path
import runpy
import sys

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert, arch_full_phase as full
from test_arch_003_experts import Transport, snapshot
from test_arch_007_full_phase import Transport as FullTransport


def profiles():
    return [
        (
            expert,
            expert.ExpertProfile(role, role, 7, "gpt-6.1-sol", "low", "/bin/echo"),
            Transport(candidate=False, roles=[]),
        )
        for role in expert.MISSIONS
    ] + [(full, full.FullPhaseProfile(role, "/bin/echo"), FullTransport()) for role in full.ROLES]


@pytest.mark.parametrize("module,legacy,transport", profiles(), ids=lambda value: getattr(value, "role", None))
def test_explicit_model_upgrade_changes_only_model_identity_and_requires_matching_receipt(module, legacy, transport):
    old_payload = legacy.payload()
    current = replace(legacy, model="gpt-6.2-sol")
    new_payload = current.payload()
    assert new_payload == {**old_payload, "config": {**old_payload["config"], "model": "gpt-6.2-sol"}}
    assert expert.digest(new_payload) != expert.digest(old_payload)
    # A saved historical config is never silently translated to the new model.
    assert type(legacy)(**old_payload["config"]).payload() == old_payload
    context = {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC)), "subject_sha256": ""}
    old_trace = module.invoke(legacy, context, transport)
    assert old_trace["status"] == "COMPLETED"
    assert module.invoke(current, context, lambda request: old_trace["provider_receipt"])["status"] == "DEFERRED"
    current_trace = module.invoke(current, context, lambda request: {**transport(request), "model": "gpt-6.2-sol"})
    assert current_trace["status"] == "COMPLETED"
    assert (
        module.invoke(current, context, lambda request: current_trace["provider_receipt"])["output"]
        == current_trace["output"]
    )
    assert module.invoke(legacy, context, lambda request: current_trace["provider_receipt"])["status"] == "DEFERRED"
    with pytest.raises(ValueError):
        replace(current, effort="medium").payload()
    with pytest.raises(ValueError):
        replace(current, model="gpt-6.2").payload()


@pytest.mark.parametrize(
    "script,role,transport",
    [
        ("manage_arch_experts.py", "main_select", Transport()),
        ("manage_arch_full_phase.py", "main_plan", FullTransport()),
    ],
)
@pytest.mark.parametrize("model_arg", [None, "gpt-6.1-sol"])
def test_registry_qualification_defaults_current_and_allows_explicit_legacy(
    tmp_path, monkeypatch, script, role, transport, model_arg
):
    namespace = runpy.run_path(str(Path(__file__).parents[2] / "scripts" / script))
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"allowed_refs": ["fixture"], "snapshot": {"purpose": "RESEARCH"}}))
    registry = tmp_path / "registry.json"
    expected = model_arg or "gpt-6.2-sol"

    def provider(request):
        assert request["model"] == expected
        assert request["effort"] == "low"
        return {**transport(request), "model": expected}

    namespace["main"].__globals__["OfficialCodexAppServerTransport"] = lambda **kwargs: provider
    argv = [
        script,
        "qualify",
        "--registry",
        str(registry),
        "--context",
        str(context),
        "--runner-binary",
        "/bin/echo",
        "--roles",
        role,
    ]
    if model_arg:
        argv += ["--model", model_arg]
    monkeypatch.setattr(sys, "argv", argv)
    assert namespace["main"]() == 0
    entry = json.loads(registry.read_text())["profiles"][role]
    assert entry["config"]["model"] == expected
    assert entry["qualification"]["provider_receipt"]["model"] == expected
