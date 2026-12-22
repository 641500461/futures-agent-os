"""Authorized per-call token boundary, independent of graph reservation limits."""

from datetime import UTC, datetime
import json

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert, arch_full_phase as full
from futures_agent_os.agent_orchestration.arch_model_budget import model_budget_policy, token_budget_warnings
from futures_agent_os.adapters.arch008_native_research import RecordingBoundedTransport
from test_arch_003_experts import Transport as ExpertTransport, snapshot
from test_arch_007_full_phase import Transport as FullTransport


def context():
    return {"allowed_refs": ["source"], "snapshot": snapshot(datetime.now(UTC)), "subject_sha256": ""}


@pytest.mark.parametrize("total", [27999, 28000, 32000, 32001])
@pytest.mark.parametrize("kind", ["expert", "full", "native"])
def test_exact_total_boundaries_are_nonblocking_until_cap(monkeypatch, total, kind):
    usage = {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}
    if kind == "native":
        record = {}
        call = RecordingBoundedTransport(lambda request: {"status": "completed", "usage": usage}, record)
        if total > 50000:
            with pytest.raises(ValueError, match="BUDGET_EXCEEDED"):
                call({"max_output_tokens": 4000, "input": json.dumps(context())})
        else:
            call({"max_output_tokens": 4000, "input": json.dumps(context())})
            assert bool(record["token_budget_warnings"]) is (total >= 28000)
        return
    module = expert if kind == "expert" else full
    monkeypatch.setattr(module, "runner_identity", lambda _: {})
    profile = (
        expert.ExpertProfile("main_select", "test", 1, "gpt-6.1-sol", "low", "/test/runner", max_tokens=32000)
        if kind == "expert"
        else full.FullPhaseProfile("main_plan", "/test/runner", max_tokens=32000)
    )
    base = ExpertTransport(candidate=False, roles=[]) if kind == "expert" else FullTransport()

    def call(request):
        result = base(request)
        result["usage"] = usage
        return result

    trace = module.invoke(profile, context(), call)
    assert trace["status"] == ("DEFERRED" if total > 32000 else "COMPLETED")
    if total <= 32000:
        assert bool(trace["token_budget_warnings"]) is (total >= 28000)
        assert trace["profile"]["model_budget_policy"] == model_budget_policy()


@pytest.mark.parametrize("bad", [-1, None, float("nan"), True])
@pytest.mark.parametrize("kind", ["expert", "full", "native"])
def test_invalid_usage_never_becomes_valid_or_warning(monkeypatch, bad, kind):
    usage = {"inputTokens": bad, "outputTokens": 100, "totalTokens": 28000}
    if kind == "native":
        record = {}
        call = RecordingBoundedTransport(lambda request: {"status": "completed", "usage": usage}, record)
        with pytest.raises(ValueError, match="OBSERVED_USAGE_REQUIRED"):
            call({"max_output_tokens": 4000})
        assert "token_budget_warnings" not in record
        return
    module = expert if kind == "expert" else full
    monkeypatch.setattr(module, "runner_identity", lambda _: {})
    profile = (
        expert.ExpertProfile("main_select", "test", 1, "gpt-6.1-sol", "low", "/test/runner", max_tokens=32000)
        if kind == "expert"
        else full.FullPhaseProfile("main_plan", "/test/runner", max_tokens=32000)
    )
    base = ExpertTransport(candidate=False, roles=[]) if kind == "expert" else FullTransport()
    trace = module.invoke(profile, context(), lambda request: {**base(request), "usage": usage})
    assert trace["status"] == "DEFERRED" and "token_budget_warnings" not in trace


def test_native_requested_output_limit_remains_enforced():
    record = {}
    call = RecordingBoundedTransport(
        lambda request: {
            "status": "completed",
            "usage": {"inputTokens": 1000, "outputTokens": 4001, "totalTokens": 5001},
        },
        record,
    )
    with pytest.raises(ValueError, match="BUDGET_EXCEEDED"):
        call({"max_output_tokens": 4000})


def test_warning_breakdown_is_reproducible_without_input_values():
    inputs = {"snapshot": {"private_text": "sensitive market context"}, "upstream": ["artifact"] * 7}
    usage = {"inputTokens": 27900, "outputTokens": 100, "totalTokens": 28000}
    result = token_budget_warnings("main_synthesize", usage, inputs)
    assert result == token_budget_warnings("main_synthesize", usage, inputs)
    assert "sensitive market context" not in json.dumps(result)
    assert set(result[0]["input_field_bytes"]) == set(inputs)
    assert result[0]["nonblocking"] is True


def test_budget_policy_changes_all_role_identities(monkeypatch):
    for module, roles in ((expert, expert.MISSIONS), (full, full.ROLES)):
        monkeypatch.setattr(module, "runner_identity", lambda _: {})
        for role in roles:
            profile = (
                expert.ExpertProfile(role, "test", 1, "gpt-6.1-sol", "low", "/test/runner", max_tokens=32000)
                if module is expert
                else full.FullPhaseProfile(role, "/test/runner", max_tokens=32000)
            )
            payload = profile.payload()
            assert payload["config"]["max_tokens"] == 32000
            assert payload["model_budget_policy"]["warning_total_tokens"] == 28000
            old = {**payload, "config": {**payload["config"], "max_tokens": 20000}}
            old.pop("model_budget_policy")
            assert module.digest(old) != module.digest(payload)


def test_all_fourteen_roles_accept_warning_and_exact_cap(monkeypatch):
    for module, roles in ((expert, expert.MISSIONS), (full, full.ROLES)):
        monkeypatch.setattr(module, "runner_identity", lambda _: {})
        for role in roles:
            profile = (
                expert.ExpertProfile(role, "test", 1, "gpt-6.1-sol", "low", "/test/runner", max_tokens=32000)
                if module is expert
                else full.FullPhaseProfile(role, "/test/runner", max_tokens=32000)
            )
            base = ExpertTransport(candidate=False, roles=[]) if module is expert else FullTransport()
            for total in (28000, 32000):

                def call(request):
                    result = base(request)
                    result["usage"] = {"inputTokens": total - 100, "outputTokens": 100, "totalTokens": total}
                    return result

                trace = module.invoke(profile, context(), call)
                assert trace["status"] == "COMPLETED", (role, trace)
                assert trace["token_budget_warnings"][0]["role"] == role


@pytest.mark.parametrize("bad", [50001, None, float("nan"), True, -1])
def test_profile_upper_bounds_reject_invalid_caps(monkeypatch, bad):
    for module, profile in (
        (expert, expert.ExpertProfile("main_select", "test", 1, "gpt-6.1-sol", "low", "/test/runner", max_tokens=bad)),
        (full, full.FullPhaseProfile("main_plan", "/test/runner", max_tokens=bad)),
    ):
        monkeypatch.setattr(module, "runner_identity", lambda _: {})
        if bad is None and module is expert:
            assert profile.payload()["config"]["max_tokens"] is None
        else:
            with pytest.raises(ValueError):
                profile.payload()


@pytest.mark.parametrize("specialists", [6, 7])
def test_full_large_input_fan_in_accepts_all_calls_at_cap_without_dropping_facts(tmp_path, specialists):
    from copy import deepcopy
    from test_arch_003_experts import coordinator, MemoryJournal
    from test_arch_008_research_model_view import snapshot as bulky_snapshot
    from futures_agent_os.agent_orchestration.research_model_view import BAR_COLUMNS

    now = datetime.now(UTC)
    full_snapshot = snapshot(now)
    bulky = bulky_snapshot()
    full_snapshot.update(
        {key: bulky[key] for key in ("research_bars", "research_fields", "research_bar_coverage") if key in bulky}
    )
    for field in full_snapshot["research_fields"].values():
        field["available_at"] = now.isoformat()
    # Additional research prose stays in the large fixture, not in warning metadata.
    full_snapshot["negative_evidence"] = ["negative evidence retained " * 1000] * 8
    original = deepcopy(full_snapshot)

    class AtCapTransport(ExpertTransport):
        def __call__(self, request):
            response = super().__call__(request)
            response["usage"] = {"inputTokens": 31000, "outputTokens": 1000, "totalTokens": 32000}
            return response

    transport = AtCapTransport()
    owner = coordinator(tmp_path, now, transport)
    if specialists == 7:
        owner.execution_policy = {
            "mode": "ADVISOR_REQUIRED",
            "registered": True,
            "policy_ref": "governance:fixture",
            "version": 1,
            "registered_algorithms": ["MARKET", "LIMIT"],
        }
    result = owner.run(full_snapshot, now, MemoryJournal(), "large-synthetic-budget-test")
    assert result["candidate_ready"] is True, result
    assert len(transport.inputs["main_synthesize"]["expert_artifacts"]) == specialists
    assert len(result["traces"]) == specialists + 2
    assert result["usage"]["tokens_including_checkpoint_receipts"] == (specialists + 2) * 32000
    assert result["graph_budget"]["max_tokens"] == 288000
    assert result["graph_budget"]["specialist_max_tokens"] == 224000
    assert result["graph_budget"]["max_model_calls"] == 9
    assert result["graph_budget"]["max_wall_seconds"] == 120
    assert result["graph_budget"]["specialist_wall_seconds"] == 65
    for role, trace in result["traces"].items():
        assert trace["status"] == "COMPLETED"
        warning = trace["token_budget_warnings"][0]
        assert warning["role"] == role and warning["total_tokens"] == 32000
        assert warning["nonblocking"] is True
        model_snapshot = transport.inputs[role]["snapshot"]
        rows = model_snapshot["research_data"]["bar_table"]["rows"]
        assert len(rows) == 40
        assert rows == [[bar[column] for column in BAR_COLUMNS] for bar in original["research_bars"]]
        assert model_snapshot["negative_evidence"] == original["negative_evidence"]
        assert model_snapshot["portfolio_facts"] == original["portfolio_facts"]
        assert model_snapshot["risk_facts"] == original["risk_facts"]
        assert "negative evidence retained" not in json.dumps(warning)
    assert full_snapshot == original
