"""Strategy-only finite opt-in, qualified fan-in reservations and passive replay."""

from dataclasses import replace
from datetime import UTC, datetime
import json

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert, arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy
from test_arch_003_experts import MemoryJournal, Transport, coordinator, snapshot


def profile(role="strategy", cap=50000):
    return expert.ExpertProfile(role, "test", 6, "gpt-6.1-sol", "low", "/bin/echo", max_tokens=cap)


@pytest.mark.parametrize("total", [27999, 28000, 32000, 32019, 49999, 50000, 50001])
def test_strategy_finite_total_budget_retains_request_and_warning_policy(total):
    base = Transport(candidate=False)
    requests = []

    def transport(request):
        requests.append(request)
        return {**base(request), "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}}

    inputs = {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))}
    trace = expert.invoke(profile(), inputs, transport)
    assert trace["status"] == ("DEFERRED" if total > 50000 else "COMPLETED"), trace
    assert trace["budget"] == {"tokens": 50000, "wall_seconds": 15, "tools": 0}
    request = requests[0]
    assert request["instructions"] == expert.prompt("strategy", 6)
    assert request["output_schema"] == expert.schema("strategy")
    assert request["input"] == expert.canonical(inputs)
    assert request["effort"] == "low" and request["tools"] == () and request["timeout_seconds"] == 15
    assert request["model_budget_policy"]["max_total_tokens"] == 50000
    if total <= 50000:
        assert bool(trace["token_budget_warnings"]) == (total >= 28000)
        if total >= 28000:
            assert trace["token_budget_warnings"][0]["max_total_tokens"] == 50000
    else:
        assert trace["token_usage_validation"]["code"] == "OBSERVED_TOTAL_EXCEEDS_LOCAL_CAP"


@pytest.mark.parametrize("bad", [50001, None, True, -1, 50000.0])
def test_strategy_cap_requires_finite_exact_integer(bad):
    with pytest.raises(ValueError):
        profile(cap=bad).payload()


@pytest.mark.parametrize("role", sorted(set(expert.MISSIONS) - {"main_synthesize", "strategy"}))
def test_other_experts_can_take_current_budget(role):
    assert profile(role).payload()["model_budget_policy"]["max_total_tokens"] == 50000
    assert model_budget_policy(role, 50000)["version"] == "arch-single-call-token-budget/3"


@pytest.mark.parametrize("role", full.ROLES)
def test_other_full_phase_roles_stay_bounded(role):
    assert full.FullPhaseProfile(role, "/bin/echo").payload()["config"]["max_tokens"] == 50000
    with pytest.raises(ValueError):
        full.FullPhaseProfile(role, "/bin/echo", max_tokens=50001).payload()


def test_opt_in_identity_changes_only_strategy_budget():
    old, new = profile(cap=32000).payload(), profile().payload()
    assert old["model_budget_policy"] == model_budget_policy()
    assert {k: v for k, v in old.items() if k not in {"config", "model_budget_policy"}} == {
        k: v for k, v in new.items() if k not in {"config", "model_budget_policy"}
    }
    assert old["config"] == {**new["config"], "max_tokens": 32000}
    assert expert.digest(old) != expert.digest(new)
    assert new["model_budget_policy"]["specialist_aggregate_token_cap"] == 242000
    assert new["model_budget_policy"]["graph_aggregate_token_cap"] == 306000


def test_old_strategy_receipt_cannot_be_relabelled(tmp_path):
    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    root["profiles"]["strategy"]["config"]["max_tokens"] = 50000
    owner.registry.path.write_text(expert.canonical(root))
    with pytest.raises(ValueError, match="EXPERT_QUALIFICATION_CHANGED"):
        owner.registry.resolve("strategy", snapshot(now), now)


@pytest.mark.parametrize("selector_cap", [32000, None])
@pytest.mark.parametrize("synthesis_cap", [32000, 50000])
@pytest.mark.parametrize("strategy_total", [32019, 50000, 50001])
def test_full_graph_qualified_strategy_reservation_and_checkpoint_replay(
    tmp_path, selector_cap, synthesis_cap, strategy_total
):
    now = datetime.now(UTC)

    class AtCap(Transport):
        def __call__(self, request):
            result = super().__call__(request)
            role = request["instructions"].split("role=", 1)[1].split(".", 1)[0]
            total = {
                "main_select": 750000 if selector_cap is None else 32000,
                "strategy": strategy_total,
                "main_synthesize": synthesis_cap,
            }.get(role, 32000)
            return {**result, "usage": {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}}

    transport = AtCap()
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    original = json.loads(owner.registry.path.read_text())
    for role, cap in (("strategy", 50000), ("main_select", selector_cap), ("main_synthesize", synthesis_cap)):
        entry = root["profiles"][role]
        candidate = replace(expert.ExpertProfile(**entry["config"]), max_tokens=cap)
        # A valid qualification is separate from a later runtime overshoot.
        receipt = expert.invoke(candidate, entry["qualification"]["input"], Transport())
        assert receipt["status"] == "COMPLETED"
        entry.update(config=receipt["profile"]["config"], qualification=receipt)
    for role in set(root["profiles"]) - {"strategy", "main_select", "main_synthesize"}:
        assert root["profiles"][role] == original["profiles"][role]
    root["activation"]["profiles_sha256"] = expert.digest(
        {key: entry["qualification"]["profile_sha256"] for key, entry in root["profiles"].items()}
    )
    owner.registry.path.write_text(expert.canonical(root))
    owner.transport = transport
    owner.execution_policy = {
        "mode": "ADVISOR_REQUIRED",
        "registered": True,
        "policy_ref": "fixture:policy",
        "version": 1,
        "registered_algorithms": ["MARKET", "LIMIT"],
    }
    journal = MemoryJournal()
    result = owner.run(snapshot(now), now, journal, "strategy50")
    assert result["candidate_ready"] is (strategy_total <= 50000), result
    assert result["traces"]["strategy"]["status"] == ("COMPLETED" if strategy_total <= 50000 else "DEFERRED")
    budget = result["graph_budget"]
    assert budget["specialist_max_tokens"] == 242000
    assert budget["per_call_max_tokens_by_role"]["strategy"] == 50000
    assert budget["max_tokens"] == (None if selector_cap is None else 32000 + 242000 + synthesis_cap)
    if selector_cap is None:
        assert budget["bounded_calls_max_tokens"] == 242000 + synthesis_cap
    assert budget["max_wall_seconds"] == 120 and budget["specialist_wall_seconds"] == 65
    assert budget["max_model_calls"] == 9 and budget["max_tools"] == 0
    assert result["execution_authority"] is False and result["side_effects"] == []
    if strategy_total <= 50000:
        assert result["usage"]["tokens_including_checkpoint_receipts"] == (
            (750000 if selector_cap is None else 32000) + 192000 + strategy_total + synthesis_cap
        )
        calls = len(transport.calls)
        replay = owner.run(snapshot(now), now, journal, "strategy50")
        assert replay["candidate_ready"] is True
        assert replay["usage"]["new_provider_turns"] == 0
        assert replay["usage"]["reused_provider_turns"] == 9
        assert replay["graph_budget"] == budget
        assert len(transport.calls) == calls


@pytest.mark.parametrize("error", [ValueError, expert.RuntimeBindingError])
def test_reservation_discovery_failure_keeps_normal_worker_and_fan_in_semantics(tmp_path, monkeypatch, error):
    now = datetime.now(UTC)
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)
    declared_cap, resolve = owner.registry.declared_specialist_cap, owner.registry.resolve
    discovery_calls, strategy_resolves = [], []

    def unavailable_plan(role):
        if role == "strategy":
            discovery_calls.append(role)
            raise error("EXPERT_QUALIFICATION_CHANGED")
        return declared_cap(role)

    def fresh_resolve(role, data, as_of):
        if role == "strategy":
            strategy_resolves.append(role)
        return resolve(role, data, as_of)

    monkeypatch.setattr(owner.registry, "declared_specialist_cap", unavailable_plan)
    monkeypatch.setattr(owner.registry, "resolve", fresh_resolve)
    result = owner.run(snapshot(now), now, MemoryJournal(), "reservation-discovery-failure")
    assert result["candidate_ready"] is True, result
    assert discovery_calls == ["strategy"]
    assert strategy_resolves == ["strategy", "strategy"]  # dispatch + final validation, no retry.
    assert "strategy" in transport.calls and "main_synthesize" in transport.calls
    assert result["graph_budget"]["specialist_max_tokens"] == 224000
    assert "qualification_failures" not in result


@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("error", [ValueError, expert.RuntimeBindingError])
def test_actual_strategy_qualification_failure_blocks_provider_without_generic_retry(
    tmp_path, monkeypatch, persistent, error
):
    now = datetime.now(UTC)
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)
    resolve = owner.registry.resolve
    strategy_resolves = []

    def unavailable_dispatch(role, data, as_of):
        if role == "strategy":
            strategy_resolves.append(role)
            if persistent or len(strategy_resolves) == 1:
                raise error("EXPERT_QUALIFICATION_CHANGED")
        return resolve(role, data, as_of)

    monkeypatch.setattr(owner.registry, "resolve", unavailable_dispatch)
    result = owner.run(snapshot(now), now, MemoryJournal(), "actual-qualification-failure")
    assert result["candidate_ready"] is False and result["decision"] == "DEFER"
    assert strategy_resolves == ["strategy"]  # actual failure is never retried.
    assert "strategy" not in transport.calls
    assert "market_regime" in transport.calls and "research" in transport.calls
    assert "main_synthesize" in transport.calls
    executions = {item["task"]["task_key"]: item for item in result["fan_in"]["executions"]}
    assert executions["strategy"]["status"] == "FAILED"
    assert result["graph_budget"]["specialist_max_tokens"] == 224000
    if error is expert.RuntimeBindingError:
        assert result["failure_context"] == {"stage": "QUALIFICATION_RESOLVE", "role": "strategy"}


def test_legacy_strategy_still_rejects_observed_total_above_32000():
    base = Transport(candidate=False)
    trace = expert.invoke(
        profile(cap=32000),
        {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))},
        lambda request: {**base(request), "usage": {"inputTokens": 31919, "outputTokens": 100, "totalTokens": 32019}},
    )
    assert trace["status"] == "DEFERRED"
    assert trace["token_usage_validation"]["local_total_token_cap"] == 32000


@pytest.mark.parametrize(
    "usage",
    [
        {"inputTokens": 49900, "outputTokens": 100, "totalTokens": 49999},
        {"inputTokens": -1, "outputTokens": 1, "totalTokens": 0},
        {"inputTokens": True, "outputTokens": 100, "totalTokens": 101},
        {"inputTokens": 49900, "outputTokens": 100, "totalTokens": 50000, "reasoningOutputTokens": 101},
    ],
)
def test_strategy_opt_in_retains_exact_consistent_usage_validation(usage):
    base = Transport(candidate=False)
    trace = expert.invoke(
        profile(),
        {"allowed_refs": ["fixture"], "snapshot": snapshot(datetime.now(UTC))},
        lambda request: {**base(request), "usage": usage},
    )
    assert trace["status"] == "DEFERRED"
    assert "token_budget_warnings" not in trace
