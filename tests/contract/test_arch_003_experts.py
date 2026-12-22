"""No provider calls: exact-profile fixtures prove graph correctness only."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from threading import Lock

import pytest

from futures_agent_os.agent_orchestration.arch_experts import (
    ExpertProfile,
    ExpertRegistry,
    ExpertShadowCoordinator,
    KINDS,
    MISSIONS,
    canonical,
    digest,
    invoke,
)


class MemoryJournal:
    def __init__(self):
        self.entries = {}
        self.lock = Lock()

    def get(self, key, request_hash):
        with self.lock:
            saved = self.entries.get(key)
            if saved and saved[0] != request_hash:
                raise ValueError("checkpoint drift")
            return json.loads(canonical(saved[1])) if saved else None

    def put(self, key, request_hash, trace):
        with self.lock:
            self.entries.setdefault(key, (request_hash, json.loads(canonical(trace))))
        return self.get(key, request_hash)


class Transport:
    def __init__(self, *, roles=None, candidate=True, change=None):
        self.roles = list(KINDS) if roles is None else roles
        self.candidate = candidate
        self.change = change or {}
        self.calls = []
        self.inputs = {}
        self.lock = Lock()

    def __call__(self, request):
        role = request["instructions"].split("role=", 1)[1].split(".", 1)[0]
        context = json.loads(request["input"])
        refs = context["allowed_refs"]
        with self.lock:
            self.calls.append(role)
            self.inputs[role] = context
        output = {
            "decision": "CANDIDATE" if self.candidate else "NO_TRADE",
            "summary": "fixture inference",
            "roles": self.roles if role == "main_select" else [],
            "evidence_refs": refs,
            "counter_evidence_refs": [],
            "unknowns": [],
            "warnings": [],
            "confidence": "0.5",
            "severity": "NONE",
            "claims": [],
        }
        target = context.get("selected_research_binding") or {
            "hypothesis_ref": "fixture:hypothesis",
            "strategy_ref": "fixture:strategy",
            "strategy_version": "1",
            "scope": {"instrument": "fixture:instrument", "decision_scope": "research"},
            "horizon": "fixture:horizon",
        }
        if role in {"main_select", "main_synthesize"}:
            output.update(research_binding=target if self.candidate else None, learning_consumption=[])
        if role == "strategy":
            output["research_binding"] = target if self.candidate else None
        if role == "strategy":
            output["strategy_intent"] = {
                "thesis": "trend",
                "invalidation": "break",
                "target_risk": "small",
                "exit_intent": "exit on invalidation",
                "stop_condition": "below structure",
                "max_loss": "10",
            }
        if role == "pre_trade_critic":
            output["critic_verdict"] = "PASS"
        output.update(self.change.get(role, {}))
        return {
            "status": "completed",
            "timed_out": False,
            "model": "gpt-6.1-sol",
            "reasoning_effort": "low",
            "model_provider": "openai",
            "provider_response_observed": True,
            "reroutes": [],
            "dynamic_calls": [],
            "server_requests": [],
            "item_types": ["agentMessage"],
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            "final_texts": [canonical(output)],
        }


def snapshot(now):
    owner_base = {
        "owner": "deterministic_domain",
        "schema_version": "owner-research-snapshot-v1",
        "account_id": "isolated",
        "decision_scope": "research",
        "available_at": now.isoformat(),
        "as_of": now.isoformat(),
    }
    return {
        "snapshot_at": now.isoformat(),
        "purpose": "RESEARCH",
        "account_id": "isolated",
        "decision_scope": "research",
        "source": "fixture-not-live",
        "quote_records": [{"snapshot_id": "source", "as_of": now.isoformat()}],
        "portfolio_facts": {
            **owner_base,
            "source_ref": "owner:portfolio:1",
            "cash": "1000000",
            "equity": "1000000",
            "positions": [],
            "exposures": {},
        },
        "risk_facts": {
            **owner_base,
            "source_ref": "owner:risk:1",
            "risk_status": "APPROVE",
            "reserved_risk": "0",
            "available_risk": "10000",
            "limits": {"max_loss": "10000"},
        },
        "research_fields": {
            key: {
                "purpose": "RESEARCH",
                "licensed": True,
                "is_trade_data": True,
                "value": [1],
                "source_ref": "fixture:" + key,
                "available_at": now.isoformat(),
            }
            for key in ("ohlcv", "volume", "open_interest")
        },
    }


def registry(tmp_path, now, omit=()):
    context = {
        "allowed_refs": ["qualification-fixture"],
        "snapshot": {"purpose": "RESEARCH"},
        "selected_research_binding": {
            "hypothesis_ref": "fixture:hypothesis",
            "strategy_ref": "fixture:strategy",
            "strategy_version": "1",
            "scope": {"instrument": "fixture:instrument", "decision_scope": "research"},
            "horizon": "fixture:horizon",
        },
    }
    profiles = {}
    transport = Transport()
    for role in MISSIONS:
        if role in omit:
            continue
        profile = ExpertProfile(role, role, 1, "gpt-6.1-sol", "low", "/bin/echo", max_tokens=32000)
        receipt = invoke(profile, context, transport)
        assert receipt["status"] == "COMPLETED"
        profiles[role] = {"config": receipt["profile"]["config"], "qualification": receipt}
    root = {
        "profiles": profiles,
        "activation": {
            "mode": "SHADOW",
            "account_id": "isolated",
            "decision_scope": "research",
            "active_from": (now - timedelta(minutes=1)).isoformat(),
            "active_until": (now + timedelta(hours=1)).isoformat(),
            "profiles_sha256": digest(
                {role: entry["qualification"]["profile_sha256"] for role, entry in profiles.items()}
            ),
        },
    }
    path = tmp_path / "registry.json"
    path.write_text(canonical(root))
    return ExpertRegistry(path)


def coordinator(tmp_path, now, transport, **kwargs):
    return ExpertShadowCoordinator(
        registry(tmp_path, now, **kwargs),
        transport,
        None,
        {"mode": "DETERMINISTIC", "registered": True, "policy_ref": "governance:fixture", "version": 1},
    )


def test_candidate_runs_dependency_graph_main_consumes_and_shadow_never_trades(tmp_path):
    now = datetime.now(UTC)
    transport = Transport()
    journal = MemoryJournal()
    owner = coordinator(tmp_path, now, transport)
    result = owner.run(snapshot(now), now, journal, "run")
    assert result["candidate_ready"] is True, result
    assert result["decision"] == "DEFER"
    assert result["side_effects"] == [] and result["execution_authority"] is False
    assert set(transport.calls) == set(MISSIONS) - {"execution_advisor"}
    assert set(transport.inputs["pre_trade_critic"]["upstream"]) == {"strategy"}
    assert set(transport.inputs["portfolio"]["upstream"]) == {"strategy", "pre_trade_critic"}
    assert len(transport.inputs["main_synthesize"]["expert_artifacts"]) == 6
    assert result["execution_policy"]["advisor_skipped"] is True
    assert all(trace["implementation_kind"] == "LLM_PROVIDER" for trace in result["traces"].values())
    assert result["catalog_version"] == "1.6"
    before = list(transport.calls)
    resumed = owner.run(snapshot(now), now, journal, "run")
    assert transport.calls == before
    assert resumed["candidate_ready"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"pre_trade_critic": {"critic_verdict": "REJECT"}},
        {"pre_trade_critic": {"critic_verdict": "REVISE"}},
        {"portfolio": {"decision": "NO_TRADE"}},
        {"risk_analyst": {"severity": "HIGH"}},
        {"market_regime": {"decision": "DEFER", "unknowns": ["state unknown"]}},
    ],
)
def test_required_disagreement_is_not_overridden_by_main(tmp_path, change):
    now = datetime.now(UTC)
    result = coordinator(tmp_path, now, Transport(change=change)).run(snapshot(now), now, MemoryJournal(), "run")
    assert result["decision"] == "DEFER" and result["candidate_ready"] is False


def test_cross_role_claim_conflict_is_preserved(tmp_path):
    now = datetime.now(UTC)
    transport = Transport(
        change={
            "research": {"claims": [{"subject": "thesis", "value": "yes", "scope": "same"}]},
            "strategy": {"claims": [{"subject": "thesis", "value": "no", "scope": "same"}]},
        }
    )
    result = coordinator(tmp_path, now, transport).run(snapshot(now), now, MemoryJournal(), "run")
    assert result["fan_in"]["conflicts"]
    assert result["candidate_ready"] is False
    assert transport.inputs["main_synthesize"]["fan_in"]["conflicts"]


@pytest.mark.parametrize("field", ["ohlcv", "volume", "open_interest", "portfolio_facts", "risk_facts"])
def test_missing_required_data_defers_without_fabrication(tmp_path, field):
    now = datetime.now(UTC)
    data = snapshot(now)
    if field in data["research_fields"]:
        del data["research_fields"][field]
    else:
        del data[field]
    result = coordinator(tmp_path, now, Transport()).run(data, now, MemoryJournal(), "run")
    assert result["decision"] == "DEFER" and result["candidate_ready"] is False
    assert field in canonical(result["fan_in"])


def test_main_selects_only_research_and_no_trade_skips_trade_roles(tmp_path):
    now = datetime.now(UTC)
    transport = Transport(roles=["research"], candidate=False)
    result = coordinator(tmp_path, now, transport).run(snapshot(now), now, MemoryJournal(), "run")
    assert set(transport.calls) <= {"main_select", "market_regime", "research", "main_synthesize"}
    assert "strategy" not in transport.calls and "pre_trade_critic" not in transport.calls
    # Research NO_TRADE is a visible conservative incomplete output.
    assert result["decision"] in {"NO_TRADE", "DEFER"}


def test_no_candidate_and_no_delegation_uses_only_main(tmp_path):
    now = datetime.now(UTC)
    transport = Transport(roles=[], candidate=False)
    result = coordinator(tmp_path, now, transport).run(snapshot(now), now, MemoryJournal(), "run")
    assert result["decision"] == "NO_TRADE" and transport.calls == ["main_select"]


def test_required_profile_missing_is_visible_and_not_impersonated(tmp_path):
    now = datetime.now(UTC)
    transport = Transport()
    result = coordinator(tmp_path, now, transport, omit=("pre_trade_critic",)).run(
        snapshot(now), now, MemoryJournal(), "run"
    )
    assert result["decision"] == "DEFER" and result["candidate_ready"] is False
    assert "pre_trade_critic" not in transport.calls
    assert any(
        item["task"]["task_key"] == "pre_trade_critic" and item["status"] == "FAILED"
        for item in result["fan_in"]["executions"]
    )


def test_execution_policy_requires_independent_advisor(tmp_path):
    now = datetime.now(UTC)
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)
    owner.execution_policy = {
        "mode": "ADVISOR_REQUIRED",
        "registered": True,
        "policy_ref": "governance:fixture",
        "version": 1,
        "registered_algorithms": ["MARKET", "LIMIT"],
    }
    result = owner.run(snapshot(now), now, MemoryJournal(), "run")
    assert result["candidate_ready"] is True, result
    assert "execution_advisor" in transport.calls


@pytest.mark.parametrize("mutation", ["activation", "prompt", "usage", "tool", "reroute", "effort", "unknown_ref"])
def test_qualification_rejects_changed_scope_profile_and_receipts(tmp_path, mutation):
    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, Transport())
    root = json.loads(owner.registry.path.read_text())
    receipt = root["profiles"]["main_select"]["qualification"]
    if mutation == "activation":
        root["activation"]["decision_scope"] = "another"
    elif mutation == "prompt":
        root["profiles"]["main_select"]["config"]["revision"] = 2
    elif mutation == "usage":
        receipt["provider_receipt"]["usage"]["totalTokens"] = 999999
    elif mutation == "tool":
        receipt["provider_receipt"]["dynamic_calls"] = ["shell"]
    elif mutation == "reroute":
        receipt["provider_receipt"]["reroutes"] = ["fallback"]
    elif mutation == "effort":
        receipt["provider_receipt"]["reasoning_effort"] = "medium"
    else:
        parsed = json.loads(receipt["provider_receipt"]["final_texts"][0])
        parsed["evidence_refs"] = ["unknown"]
        receipt["provider_receipt"]["final_texts"] = [canonical(parsed)]
    owner.registry.path.write_text(canonical(root))
    result = owner.run(snapshot(now), now, MemoryJournal(), "run")
    assert result["decision"] == "DEFER" and result["candidate_ready"] is False


def test_checkpoint_input_drift_does_not_recall_main(tmp_path):
    now = datetime.now(UTC)
    transport = Transport(roles=[], candidate=False)
    owner = coordinator(tmp_path, now, transport)
    journal = MemoryJournal()
    owner.run(snapshot(now), now, journal, "run")
    data = snapshot(now)
    data["source"] = "changed"
    result = owner.run(data, now, journal, "run")
    assert result["decision"] == "DEFER" and transport.calls == ["main_select"]


@pytest.mark.parametrize("field", ["portfolio_facts", "risk_facts"])
@pytest.mark.parametrize("mutation", ["metadata_only", "wrong_account", "wrong_scope", "future", "stale", "nan"])
def test_owner_facts_require_actual_values_scope_and_pit(tmp_path, field, mutation):
    now = datetime.now(UTC)
    data = snapshot(now)
    facts = data[field]
    if mutation == "metadata_only":
        data[field] = {"owner": "deterministic_domain", "source_ref": "metadata", "as_of": now.isoformat()}
    elif mutation == "wrong_account":
        facts["account_id"] = "other"
    elif mutation == "wrong_scope":
        facts["decision_scope"] = "other"
    elif mutation == "future":
        facts["as_of"] = (now + timedelta(seconds=1)).isoformat()
    elif mutation == "stale":
        facts["as_of"] = (now - timedelta(seconds=31)).isoformat()
    else:
        facts["cash" if field == "portfolio_facts" else "available_risk"] = "NaN"
    result = coordinator(tmp_path, now, Transport()).run(data, now, MemoryJournal(), "run")
    assert result["candidate_ready"] is False and result["decision"] == "DEFER"


def test_slow_first_run_replay_is_stable_and_uses_no_new_provider_turns(tmp_path):
    import time

    now = datetime.now(UTC)
    transport = Transport()

    class SlowTransport:
        def __call__(self, request):
            time.sleep(0.012)
            return transport(request)

    owner = coordinator(tmp_path, now, SlowTransport())
    journal = MemoryJournal()
    first = owner.run(snapshot(now), now, journal, "slow")
    second = owner.run(snapshot(now), now, journal, "slow")
    assert first["candidate_ready"] is True and second["candidate_ready"] is True
    assert len(transport.calls) == 8
    assert second["fan_in"]["total_usage"]["tokens"] == first["fan_in"]["total_usage"]["tokens"]
    assert all(trace["checkpoint_reused"] for trace in second["traces"].values())


def test_transport_receives_remaining_deadline(tmp_path):
    now = datetime.now(UTC)
    transport = Transport(roles=[], candidate=False)
    requests = []

    def checked(request):
        requests.append(request)
        assert 1 <= request["timeout_seconds"] <= 150
        return transport(request)

    result = coordinator(tmp_path, now, checked).run(snapshot(now), now, MemoryJournal(), "deadline")
    assert result["decision"] == "NO_TRADE" and len(requests) == 1
    assert result["graph_budget"]["max_wall_seconds"] == 120


@pytest.mark.parametrize(
    "bad_usage",
    [
        None,
        "invalid",
        {"totalTokens": "invalid"},
        {"inputTokens": 1, "outputTokens": 1, "totalTokens": -1},
        {"inputTokens": 1, "outputTokens": 1, "totalTokens": True},
    ],
)
def test_malformed_usage_is_defer_and_replayable(tmp_path, bad_usage):
    now = datetime.now(UTC)
    transport = Transport(roles=[], candidate=False)

    def malformed(request):
        receipt = transport(request)
        receipt["usage"] = bad_usage
        return receipt

    owner = coordinator(tmp_path, now, malformed)
    journal = MemoryJournal()
    first = owner.run(snapshot(now), now, journal, "malformed")
    second = owner.run(snapshot(now), now, journal, "malformed")
    assert first["decision"] == second["decision"] == "DEFER"
    assert second["usage"]["unknown_usage_receipts"] == ["main_select"]
    assert second["usage"]["new_provider_turns"] == 0 and len(transport.calls) == 1
    assert second["traces"]["main_select"]["provider_receipt"]["usage"] == bad_usage


def test_runner_failure_during_completion_revalidation_defers(tmp_path, monkeypatch):
    import subprocess

    now = datetime.now(UTC)
    owner = coordinator(tmp_path, now, Transport(roles=[], candidate=False))
    original = owner.registry.resolve
    calls = 0

    def fail_later(role, data, instant):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise subprocess.TimeoutExpired("pinned-runner", 2)
        return original(role, data, instant)

    monkeypatch.setattr(owner.registry, "resolve", fail_later)
    result = owner.run(snapshot(now), now, MemoryJournal(), "runner-failure")
    assert result["decision"] == "DEFER" and result["failure_code"] == "PROFILE_CHANGED"


@pytest.mark.parametrize("profile,remaining,expected", [(60, 45, 45), (60, 1, 1), (15, 45, 15), (60, 0.9, None)])
def test_provider_budget_narrows_to_profile_and_enclosing_deadline(profile, remaining, expected):
    from futures_agent_os.agent_orchestration.arch_experts import _turn_timeout

    if expected is None:
        with pytest.raises(TimeoutError):
            _turn_timeout(profile, remaining)
    else:
        assert _turn_timeout(profile, remaining) == expected


def test_qualified_long_profile_reaches_transport_and_task_budget(tmp_path):
    now = datetime.now(UTC)
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)
    root = json.loads(owner.registry.path.read_text())
    role = "research"
    profile = ExpertProfile(role, role, 1, "gpt-6.1-sol", "low", "/bin/echo", timeout_seconds=60)
    receipt = invoke(profile, {"allowed_refs": ["qualified"], "snapshot": {"purpose": "RESEARCH"}}, Transport())
    root["profiles"][role] = {"config": receipt["profile"]["config"], "qualification": receipt}
    root["activation"]["profiles_sha256"] = digest(
        {key: item["qualification"]["profile_sha256"] for key, item in root["profiles"].items()}
    )
    owner.registry.path.write_text(canonical(root))
    timeouts = {}

    def capture(request):
        current = request["instructions"].split("role=", 1)[1].split(".", 1)[0]
        timeouts[current] = request["timeout_seconds"]
        return transport(request)

    owner.transport = capture
    result = owner.run(snapshot(now), now, MemoryJournal(), "long-profile")
    assert result["candidate_ready"] is True
    assert 20 < timeouts["research"] <= 60
    research = next(item for item in result["fan_in"]["executions"] if item["task"]["task_key"] == "research")
    assert research["task"]["limits"]["max_wall_millis"] == 65000
    assert result["graph_budget"]["max_wall_seconds"] == 120
