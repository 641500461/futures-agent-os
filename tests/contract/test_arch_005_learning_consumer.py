"""Main consumption contracts; synthetic receipts prove invariants, not model behavior."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta

import pytest

from futures_agent_os.agent_orchestration.arch_experts import (
    ExpertProfile,
    LEARNING_VERSION,
    invoke,
    prompt,
    schema,
)
from test_arch_003_experts import MemoryJournal, Transport, canonical, coordinator, snapshot


def binding():
    return {
        "hypothesis_ref": "hypothesis:exact:1",
        "strategy_ref": "strategy:trend",
        "strategy_version": "1",
        "scope": {"instrument": "SHFE.ag2612", "decision_scope": "research"},
        "horizon": "5m",
    }


def learning(now):
    return {
        "result_ref": "experiment:closed-episode:1",
        "binding": binding(),
        "verdict": "REJECT",
        "governance": {"activation_allowed": False, "default_memory_changed": False},
        "recorded_at": (now - timedelta(seconds=1)).isoformat(),
        "source_episode_key": "closed:1",
        "frozen_sha256": "f" * 64,
        "experiment_sha256": "e" * 64,
        "source_refs": ["fill:entry", "fill:exit", "ledger:fee"],
        "implementation_kind": "DETERMINISTIC_GROK006_FIVE_TOOL_REPLAY",
        "limitations": ["research only"],
    }


class ConsumerTransport(Transport):
    def __init__(self, *, decisions=None, mutate=None, **kwargs):
        super().__init__(**kwargs)
        self.decisions = decisions or {}
        self.mutate = mutate

    def __call__(self, request):
        receipt = super().__call__(request)
        role = request["instructions"].split("role=", 1)[1].split(".", 1)[0]
        context = json.loads(request["input"])
        if role not in {"main_select", "main_synthesize"}:
            return receipt
        output = json.loads(receipt["final_texts"][0])
        output["decision"] = self.decisions.get(role, output["decision"])
        output["research_binding"] = context["snapshot"].get("research_binding")
        output["learning_consumption"] = [
            {
                "result_ref": item["result_ref"],
                "disposition": "KEEP" if item["binding"] == output["research_binding"] else "OUT_OF_SCOPE",
                "reason": "Maintain NO_TRADE: matching independent experiment rejects this exact hypothesis."
                if item["binding"] == output["research_binding"]
                else "Different frozen hypothesis/version/scope/horizon.",
            }
            for item in context["snapshot"].get("learning_inputs", [])
        ]
        if self.mutate:
            self.mutate(output)
        receipt["final_texts"] = [canonical(output)]
        return receipt


def context(now, item=None):
    snap = {**snapshot(now), "research_binding": binding(), "learning_inputs": [item or learning(now)]}
    return {
        "snapshot": snap,
        "learning_inputs": snap["learning_inputs"],
        "allowed_refs": ["source", snap["learning_inputs"][0]["result_ref"]],
    }


def call(now, ctx, transport):
    return invoke(ExpertProfile("main_select", "consumer", 1, "gpt-6.1-sol", "low", "/bin/echo"), ctx, transport)


@pytest.mark.parametrize("roles", [[], ["market_regime"]])
def test_every_main_branch_persists_consumption_and_source_chain(tmp_path, roles):
    now = datetime.now(UTC)
    transport = ConsumerTransport(roles=roles, candidate=False)
    graph = coordinator(tmp_path, now, transport)
    snap = context(now)["snapshot"]
    journal = MemoryJournal()
    result = graph.run(snap, now, journal, "consumer")
    assert result["decision"] == ("DEFER" if roles else "NO_TRADE"), result
    expected = {"main_select", "main_synthesize"} if roles else {"main_select"}
    assert set(result["learning_consumption"]) == expected
    for role in expected:
        row = result["learning_consumption"][role][0]
        assert row["disposition"] == "KEEP" and row["reason"]
        trace = result["traces"][role]
        assert trace["input"]["snapshot"]["learning_inputs"] == [learning(now)]
        assert row["result_ref"] in trace["output"]["evidence_refs"]
        assert trace["profile"]["schema_binding"] == LEARNING_VERSION
    assert result["execution_authority"] is False and result["side_effects"] == []
    calls = list(transport.calls)
    replay = graph.run(snap, now, journal, "consumer")
    assert transport.calls == calls
    assert replay["learning_consumption"] == result["learning_consumption"]


@pytest.mark.parametrize(
    "field", ["hypothesis_ref", "strategy_ref", "strategy_version", "instrument", "decision_scope", "horizon"]
)
def test_reject_is_exact_binding_not_global_symbol_ban(field):
    now = datetime.now(UTC)
    item = learning(now)
    target = item["binding"]["scope"] if field in {"instrument", "decision_scope"} else item["binding"]
    target[field] = "different"
    receipt = call(now, context(now, item), ConsumerTransport(candidate=True))
    assert receipt["status"] == "COMPLETED", receipt
    assert receipt["output"]["decision"] == "CANDIDATE"
    assert receipt["output"]["learning_consumption"][0]["disposition"] == "OUT_OF_SCOPE"


def test_matching_reject_cannot_be_repeated_as_supported_candidate():
    now = datetime.now(UTC)
    assert call(now, context(now), ConsumerTransport(candidate=True))["status"] == "DEFERRED"
    assert call(now, context(now), ConsumerTransport(candidate=False))["status"] == "COMPLETED"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda output: output.update(learning_consumption=[]),
        lambda output: output["learning_consumption"][0].update(reason="  "),
        lambda output: output["learning_consumption"][0].update(result_ref="invented"),
        lambda output: output["learning_consumption"][0].update(disposition="OUT_OF_SCOPE"),
        lambda output: output.update(evidence_refs=["source"]),
        lambda output: output.update(research_binding=None),
    ],
)
def test_consumption_omission_wrong_scope_uncited_or_evaded_target_fails_closed(mutation):
    now = datetime.now(UTC)
    result = call(now, context(now), ConsumerTransport(candidate=False, mutate=mutation))
    assert result["status"] == "DEFERRED"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda item, now: item.update(recorded_at=(now + timedelta(seconds=1)).isoformat()),
        lambda item, now: item["governance"].update(activation_allowed=True),
        lambda item, now: item["governance"].update(default_memory_changed=True),
    ],
)
def test_future_and_activation_claims_cannot_enter_consumption(mutation):
    now = datetime.now(UTC)
    item = learning(now)
    mutation(item, now)
    assert call(now, context(now, item), ConsumerTransport(candidate=False))["status"] == "DEFERRED"


def test_context_cannot_swap_frozen_results_and_checkpoint_cannot_reuse_changed_input(tmp_path):
    now = datetime.now(UTC)
    ctx = context(now)
    ctx["learning_inputs"] = []
    assert call(now, ctx, ConsumerTransport(candidate=False))["status"] == "DEFERRED"
    graph = coordinator(tmp_path, now, ConsumerTransport(roles=[], candidate=False))
    journal = MemoryJournal()
    snap = context(now)["snapshot"]
    assert graph.run(snap, now, journal, "run")["decision"] == "NO_TRADE"
    changed = copy.deepcopy(snap)
    changed["learning_inputs"][0]["limitations"].append("new input")
    assert graph.run(changed, now, journal, "run")["failure_code"] == "ValueError"


def test_new_main_contract_changes_exact_profile_binding_only():
    assert LEARNING_VERSION in prompt("main_select")
    assert LEARNING_VERSION in prompt("main_synthesize")
    assert LEARNING_VERSION not in prompt("research")
    assert "learning_consumption" in schema("main_select")["required"]
    assert "learning_consumption" not in schema("research")["required"]


def test_truncated_learning_cannot_silently_qualify_candidate_but_research_continues(tmp_path):
    now = datetime.now(UTC)
    snap = snapshot(now)
    snap["learning_input_selection"] = {"total": 101, "selected": 100, "omitted_count": 1}
    candidate = coordinator(tmp_path, now, Transport()).run(snap, now, MemoryJournal(), "candidate")
    assert candidate["decision"] == "DEFER" and candidate["candidate_ready"] is False
    assert candidate["learning_limitations"]
    research = coordinator(tmp_path, now, Transport(roles=[], candidate=False)).run(
        snap, now, MemoryJournal(), "research"
    )
    assert research["decision"] == "NO_TRADE" and research["learning_limitations"]


@pytest.mark.parametrize("canonical_account", [True, False])
def test_source_reader_freezes_bounded_learning_and_explicit_omissions(monkeypatch, canonical_account):
    from types import SimpleNamespace
    from futures_agent_os.agent_orchestration.arch_shadow import SourceQuoteReader
    from futures_agent_os.learning_review import arch_learning

    observed = []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def begin(self):
            return self

        def execute(self, query, parameters=None):
            observed.append(str(query))
            return self

        def mappings(self):
            return self

        def all(self):
            return []

    connection = Connection()
    engine = SimpleNamespace(connect=lambda: connection)
    now = datetime.now(UTC)
    rows = [
        {**learning(now), "result_ref": "experiment:" + str(index), "selection_total_count": 101}
        for index in range(100)
    ]

    account = "00000000-0000-0000-0000-000000000001" if canonical_account else "legacy-research-scope"

    def read(conn, **kwargs):
        assert canonical_account, "noncanonical research must not attempt canonical learning lookup"
        assert conn is connection
        assert kwargs == {"account_id": account, "instrument": "SHFE.ag2612", "as_of": now}
        assert observed[0] == "SET TRANSACTION READ ONLY"
        return rows

    monkeypatch.setattr(arch_learning, "read_learning_inputs", read)
    facts = SourceQuoteReader(engine).read(
        SimpleNamespace(account_id=account, instrument="SHFE.ag2612", trading_date="2026-10-30"), now
    )
    assert facts["learning_inputs"] == (rows if canonical_account else [])
    assert facts["learning_input_selection"]["omitted_count"] == (1 if canonical_account else 0)
    assert bool(facts["learning_input_selection"]["limitations"]) == canonical_account


def test_natural_reader_snapshot_requires_explicit_candidate_target():
    now = datetime.now(UTC)
    ctx = context(now)
    ctx["snapshot"].pop("research_binding")
    # Natural SourceQuoteReader supplies results but no preselected hypothesis.
    assert call(now, ctx, ConsumerTransport(candidate=True))["status"] == "DEFERRED"
    research = call(now, ctx, ConsumerTransport(candidate=False, roles=[]))
    assert research["status"] == "COMPLETED"
    assert research["output"]["learning_consumption"][0]["disposition"] == "OUT_OF_SCOPE"


def test_strategy_artifact_cannot_change_selected_binding(tmp_path):
    now = datetime.now(UTC)
    changed = binding()
    changed["strategy_version"] = "unselected"
    transport = Transport(change={"strategy": {"research_binding": changed}})
    graph = coordinator(tmp_path, now, transport)
    result = graph.run(snapshot(now), now, MemoryJournal(), "mismatch")
    assert result["candidate_ready"] is False
    assert result["traces"]["strategy"]["status"] == "DEFERRED"
