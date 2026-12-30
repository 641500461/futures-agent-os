"""Planning-only cap reads, with provider and runner execution disabled."""

from dataclasses import asdict, replace
from datetime import datetime
import json

import pytest

from futures_agent_os.agent_orchestration import arch_experts as experts, v3_parallel
from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph


@pytest.fixture(autouse=True)
def no_external_runner(monkeypatch):
    monkeypatch.setattr(
        experts,
        "runner_identity",
        lambda binary: {
            "runner_binary_sha256": "fixture-runner",
            "runner_executable_sha256": "fixture-runner",
            "runner_executable_path": binary,
            "runner_version": "fixture/1",
        },
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("external runner/provider forbidden")

    monkeypatch.setattr(experts.subprocess, "check_output", forbidden)


def pure_registry(tmp_path, role="strategy", **changes):
    config = asdict(
        experts.ExpertProfile(role, "fixture", 6, "gpt-6.1-sol", "low", "/fixture/runner", max_tokens=32000)
    )
    config.update(changes)
    path = tmp_path / "caps.json"
    path.write_text(json.dumps({"profiles": {"strategy": {"config": config}}}))
    return experts.ExpertRegistry(path)


@pytest.mark.parametrize("cap", [1, 32000, 40000, 50000])
def test_declared_cap_is_bounded_planning_only_without_qualification_or_runner(tmp_path, monkeypatch, cap):
    registry = pure_registry(tmp_path, max_tokens=cap)

    def forbidden(*args, **kwargs):
        raise AssertionError("planning must not resolve qualification/provider/runner")

    monkeypatch.setattr(experts, "runner_identity", forbidden)
    monkeypatch.setattr(experts, "invoke", forbidden)
    assert registry.declared_specialist_cap("strategy") == max(32000, cap)


@pytest.mark.parametrize("cap", [None, True, 0, -1, 50001, "50000", 32000.0])
def test_malformed_or_uncapped_specialist_configuration_is_not_a_planning_bound(tmp_path, cap):
    registry = pure_registry(tmp_path, max_tokens=cap)
    with pytest.raises(ValueError, match="unsupported expert profile or budget"):
        registry.declared_specialist_cap("strategy")


def test_wrong_role_missing_profile_and_invalid_config_fail_closed(tmp_path):
    with pytest.raises(ValueError, match="role profile mismatch"):
        pure_registry(tmp_path, role="research").declared_specialist_cap("strategy")
    with pytest.raises(ValueError, match="SPECIALIST_CAP_ROLE_REQUIRED"):
        pure_registry(tmp_path).declared_specialist_cap("main_select")
    with pytest.raises(KeyError):
        pure_registry(tmp_path).declared_specialist_cap("portfolio")
    with pytest.raises(ValueError):
        pure_registry(tmp_path, effort="high").declared_specialist_cap("strategy")


def fixed_clock(monkeypatch, now):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(experts, "datetime", FixedDatetime)
    monkeypatch.setattr(experts, "monotonic", lambda: 0.0)
    monkeypatch.setattr(v3_parallel, "monotonic", lambda: 0.0)


@pytest.mark.parametrize("strategy_cap", [32000, 50000])
def test_same_six_role_graph_outcome_caps_and_fresh_qualification_with_six_fewer_resolves(
    tmp_path, monkeypatch, strategy_cap
):
    owner, data, now, _ = graph(
        tmp_path, Transport(roles=list(experts.REQUIRED)), requires_research=True, requires_regime=True
    )
    root = json.loads(owner.registry.path.read_text())
    entry = root["profiles"]["strategy"]
    profile = replace(experts.ExpertProfile(**entry["config"]), max_tokens=strategy_cap)
    receipt = experts.invoke(profile, entry["qualification"]["input"], Transport())
    root["profiles"]["strategy"] = {"config": asdict(profile), "qualification": receipt}
    root["activation"]["profiles_sha256"] = experts.digest(
        {r: v["qualification"]["profile_sha256"] for r, v in root["profiles"].items()}
    )
    owner.registry.path.write_text(experts.canonical(root))
    fixed_clock(monkeypatch, now)
    registry = owner.registry
    original_resolve = registry.resolve
    resolves = []

    def tracked(*args):
        resolves.append(args[0])
        return original_resolve(*args)

    monkeypatch.setattr(registry, "resolve", tracked)
    optimized = owner.run(data, now, MemoryJournal(), "same-run")
    optimized_resolves = list(resolves)
    assert optimized["candidate_ready"], optimized
    resolves.clear()

    class LegacyRegistry:
        # Shared duck-typed registries need no new method.
        def resolve(self, *args):
            return tracked(*args)

    owner.registry = LegacyRegistry()
    legacy = owner.run(data, now, MemoryJournal(), "same-run")
    assert legacy == optimized
    assert len(resolves) - len(optimized_resolves) == 6
    assert all(optimized_resolves.count(role) == 2 for role in experts.REQUIRED)
    assert all(optimized_resolves.count(role) == 2 for role in experts.MAIN_ROLES)
    assert len(resolves) == 22 and len(optimized_resolves) == 16


def test_cap_increase_after_planning_never_spends_larger_provider_budget(tmp_path, monkeypatch):
    transport = Transport()
    owner, data, now, _ = graph(tmp_path, transport)
    fixed_clock(monkeypatch, now)
    declared = owner.registry.declared_specialist_cap

    def changed_after_planning(role):
        cap = declared(role)
        if role == "strategy":
            root = json.loads(owner.registry.path.read_text())
            entry = root["profiles"][role]
            profile = replace(experts.ExpertProfile(**entry["config"]), max_tokens=50000)
            receipt = experts.invoke(profile, entry["qualification"]["input"], Transport())
            root["profiles"][role] = {"config": asdict(profile), "qualification": receipt}
            root["activation"]["profiles_sha256"] = experts.digest(
                {r: v["qualification"]["profile_sha256"] for r, v in root["profiles"].items()}
            )
            owner.registry.path.write_text(experts.canonical(root))
        return cap

    monkeypatch.setattr(owner.registry, "declared_specialist_cap", changed_after_planning)
    result = owner.run(data, now, MemoryJournal(), "changed-cap")
    assert result["decision"] == "DEFER" and not result["candidate_ready"]
    assert "strategy" not in transport.calls
    assert not result["execution_authority"] and result["side_effects"] == []


def test_planning_cap_cannot_authorize_invalid_fresh_qualification(tmp_path, monkeypatch):
    transport = Transport()
    owner, data, now, _ = graph(tmp_path, transport)
    fixed_clock(monkeypatch, now)
    root = json.loads(owner.registry.path.read_text())
    root["profiles"]["strategy"]["qualification"]["status"] = "FAILED"
    owner.registry.path.write_text(experts.canonical(root))
    # Pure cap read still succeeds, but fresh qualification blocks actual dispatch.
    assert owner.registry.declared_specialist_cap("strategy") == 32000
    result = owner.run(data, now, MemoryJournal(), "invalid-qualification")
    assert result["decision"] == "DEFER" and not result["candidate_ready"]
    assert "strategy" not in transport.calls
