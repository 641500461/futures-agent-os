"""Original owner review facts survive compact model inputs and passive replay."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json

import pytest

from futures_agent_os.agent_orchestration import arch_experts as expert
from futures_agent_os.agent_orchestration.research_model_view import research_model_view
from futures_agent_os.learning_review.arch_learning import digest
from futures_agent_os.learning_review.live_trade_reviews import validate_trade_review_inputs
from test_arch_003_experts import Transport, MemoryJournal, coordinator, snapshot as expert_snapshot
from test_arch_008_research_model_view import multicadence_snapshot

TABLE = "trade_review_research_reference_table"


def source():
    now = datetime.now(UTC)
    full = expert_snapshot(now)
    native = multicadence_snapshot()
    full.update(
        {
            key: deepcopy(value)
            for key, value in native.items()
            if key.startswith("research_bar") or key == "research_fields"
        }
    )
    for field in full["research_fields"].values():
        field["available_at"] = now.isoformat()
    for series in full["research_bar_series"].values():
        for field in series["research_fields"].values():
            field["available_at"] = now.isoformat()
    full["instrument"] = "DCE.LH2701"
    later = {"hypothesis": "独立反证", "result": {"verdict": "REJECT", "counter_evidence": ["实际来源"]}}
    full["trade_review_inputs"] = []
    for index in range(3):
        facts = {"ledger": [str(index)], "review": {"episode": str(index)}, "later_research": deepcopy(later)}
        full["trade_review_inputs"].append(
            dict(
                review_ref=f"trade-review:{index}",
                account_id=full["account_id"],
                instrument=full["instrument"],
                decision_scope=full["decision_scope"],
                implementation_kind="DETERMINISTIC_OWNER_FACT_REVIEW",
                activation_allowed=False,
                qualification_changed=False,
                facts=facts,
                source_sha256=digest(facts),
                recorded_at=(now - timedelta(minutes=1)).isoformat(),
            )
        )
    return full


def compact():
    return research_model_view(source(), full_snapshot_ref="snapshot:exact-source")


def test_exact_reconstruction_precedes_original_hash_check_and_never_mutates_view():
    raw = source()
    view = research_model_view(raw, full_snapshot_ref="snapshot:exact-source")
    original = deepcopy(view)
    assert digest(view["trade_review_inputs"][0]["facts"]) != raw["trade_review_inputs"][0]["source_sha256"]
    restored = validate_trade_review_inputs(view)
    assert restored == raw["trade_review_inputs"]
    assert view == original
    assert validate_trade_review_inputs(raw) is raw["trade_review_inputs"]
    restored[0]["facts"]["later_research"]["result"]["verdict"] = "PASS"
    assert restored[1]["facts"]["later_research"]["result"]["verdict"] == "REJECT"
    assert view == original


@pytest.mark.parametrize("index", [True, -1, 1, "0", 0.0, None])
def test_bad_indices_never_become_valid_reviews(index):
    view = compact()
    view["trade_review_inputs"][0]["facts"]["later_research"]["review_research_ref_index"] = index
    with pytest.raises(ValueError, match="trade review research reference"):
        validate_trade_review_inputs(view)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda v: v.pop(TABLE),
        lambda v: v[TABLE].update(schema_version="unsupported"),
        lambda v: v[TABLE].update(full_snapshot_ref="other"),
        lambda v: v.pop("model_view_binding"),
        lambda v: v[TABLE].update(values=[]),
        lambda v: v[TABLE].update(encoding=""),
        lambda v: v[TABLE]["source_bindings"][0].update(sha256="0" * 64),
        lambda v: v[TABLE]["source_bindings"][0].update(source_paths=[]),
        lambda v: v[TABLE]["source_bindings"].append(deepcopy(v[TABLE]["source_bindings"][0])),
        lambda v: v["trade_review_inputs"][0]["facts"]["later_research"].update(extra="ambiguous"),
        lambda v: v[TABLE]["values"][0]["result"].update(verdict="PASS"),
    ],
)
def test_malformed_or_mismatched_tables_fail_closed(mutation):
    view = compact()
    mutation(view)
    with pytest.raises(ValueError, match="trade review research reference"):
        validate_trade_review_inputs(view)


@pytest.mark.parametrize(
    "field,value",
    [
        ("account_id", "other"),
        ("instrument", "DCE.I2701"),
        ("decision_scope", "other"),
        ("source_sha256", "0" * 64),
        ("recorded_at", "2099-01-01T00:00:00+00:00"),
        ("activation_allowed", True),
        ("qualification_changed", True),
    ],
)
def test_reconstruction_never_relaxes_owner_scope_pit_or_source_hash(field, value):
    view = compact()
    view["trade_review_inputs"][0][field] = value
    with pytest.raises(ValueError, match="trade review"):
        validate_trade_review_inputs(view)


@pytest.mark.parametrize("role", ["main_select", "main_synthesize"])
@pytest.mark.parametrize("encoded", [False, True])
def test_main_roles_and_post_trade_shape_require_citations_in_raw_and_compact_inputs(role, encoded):
    raw = source()
    view = research_model_view(raw) if encoded else raw
    refs = [r["review_ref"] for r in raw["trade_review_inputs"]]
    context = {
        "snapshot": view,
        "allowed_refs": ["snapshot:source", *refs],
        "learning_inputs": [],
        "selected_research_binding": None,
    }
    profile = expert.ExpertProfile(
        role, "fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", max_tokens=None if role == "main_select" else 50000
    )
    base = Transport(candidate=False, roles=[])
    good = expert.invoke(profile, context, base)
    assert good["status"] == "COMPLETED"
    # Exact stored compact receipt replays without invoking a new provider.
    replay = expert.invoke(profile, context, lambda request: good["provider_receipt"])
    assert replay["status"] == "COMPLETED"
    missing = Transport(candidate=False, roles=[], change={role: {"evidence_refs": ["snapshot:source"]}})
    assert expert.invoke(profile, context, missing)["status"] == "DEFERRED"


def test_graph_encoder_consumers_and_checkpoint_replay_agree_on_original_reviews(tmp_path):
    full = source()
    now = datetime.fromisoformat(full["snapshot_at"])
    transport = Transport()
    owner = coordinator(tmp_path, now, transport)
    journal = MemoryJournal()
    first = owner.run(full, now, journal, "compact-review-checkpoint")
    assert first["candidate_ready"] is True, first
    assert TABLE in transport.inputs["main_select"]["snapshot"]
    assert TABLE in transport.inputs["main_synthesize"]["snapshot"]
    for role in ("main_select", "main_synthesize"):
        assert validate_trade_review_inputs(transport.inputs[role]["snapshot"]) == full["trade_review_inputs"]
    calls = len(transport.calls)
    second = owner.run(full, now, journal, "compact-review-checkpoint")
    assert second["candidate_ready"] is True
    assert len(transport.calls) == calls
    assert second["usage"]["new_provider_turns"] == 0


def test_compact_qualification_replay_uses_same_restored_source_checks(tmp_path):
    now = datetime.now(UTC)
    profile = expert.ExpertProfile("main_select", "fixture", 6, "gpt-6.1-sol", "low", "/bin/echo", max_tokens=None)
    view = compact()
    refs = [r["review_ref"] for r in view["trade_review_inputs"]]
    context = {"snapshot": view, "allowed_refs": refs, "learning_inputs": [], "selected_research_binding": None}
    receipt = expert.invoke(profile, context, Transport(candidate=False, roles=[]))
    assert receipt["status"] == "COMPLETED"
    root = dict(
        profiles={"main_select": {"config": receipt["profile"]["config"], "qualification": receipt}},
        activation={
            "mode": "SHADOW",
            "account_id": view["account_id"],
            "decision_scope": view["decision_scope"],
            "active_from": (now - timedelta(minutes=1)).isoformat(),
            "active_until": (now + timedelta(hours=1)).isoformat(),
            "profiles_sha256": expert.digest({"main_select": receipt["profile_sha256"]}),
        },
    )
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(root))
    assert expert.ExpertRegistry(path).resolve("main_select", view, now)[0] == profile
    root["profiles"]["main_select"]["qualification"]["input"]["snapshot"][TABLE]["values"][0]["result"]["verdict"] = (
        "PASS"
    )
    path.write_text(json.dumps(root))
    with pytest.raises(ValueError, match="invalid expert qualification provider receipt"):
        expert.ExpertRegistry(path).resolve("main_select", view, now)


def test_codec_metadata_cannot_replace_original_owner_fact_hash():
    view = compact()
    view[TABLE]["values"][0]["result"]["verdict"] = "PASS"
    view[TABLE]["source_bindings"][0]["sha256"] = digest(view[TABLE]["values"][0])
    with pytest.raises(ValueError, match="source facts differ"):
        validate_trade_review_inputs(view)


@pytest.mark.parametrize("encoded", [False, True])
def test_post_trade_review_callsite_and_its_checkpoint_keep_all_citations(tmp_path, monkeypatch, encoded):
    from types import SimpleNamespace

    full = source()
    now = datetime.fromisoformat(full["snapshot_at"])
    data = research_model_view(full) if encoded else full
    transport = Transport(candidate=False, roles=[])
    owner = coordinator(tmp_path, now, transport)
    journal = MemoryJournal()
    monkeypatch.setattr(expert, "PostgresExpertJournal", lambda *args: journal)
    command = SimpleNamespace(run_id="historical-closed-trade-review")
    first = owner.review(command, data, now)
    assert first["traces"]["main_synthesize"]["status"] == "COMPLETED"
    assert first["trade_review_consumption"]["main_synthesize"]["review_refs"] == [
        r["review_ref"] for r in full["trade_review_inputs"]
    ]
    calls = len(transport.calls)
    second = owner.review(command, data, now)
    assert second["research_result"] == first["research_result"]
    assert len(transport.calls) == calls
    assert second["execution_authority"] is False


def test_failed_checkpoint_remains_a_recorded_failure_until_a_new_workflow(tmp_path):
    class MissingCitation(Transport):
        def __call__(self, request):
            receipt = super().__call__(request)
            output = json.loads(receipt["final_texts"][0])
            output["evidence_refs"] = [ref for ref in output["evidence_refs"] if not ref.startswith("trade-review:")]
            receipt["final_texts"] = [expert.canonical(output)]
            return receipt

    full = source()
    now = datetime.fromisoformat(full["snapshot_at"])
    transport = MissingCitation()
    owner = coordinator(tmp_path, now, transport)
    journal = MemoryJournal()
    first = owner.run(full, now, journal, "recorded-failed-checkpoint")
    assert first["traces"]["main_select"]["status"] == "DEFERRED"
    replacement = Transport()
    owner.transport = replacement
    second = owner.run(full, now, journal, "recorded-failed-checkpoint")
    assert second["traces"]["main_select"]["status"] == "DEFERRED"
    assert second["traces"]["main_select"]["checkpoint_reused"] is True
    assert not replacement.calls
    assert second["candidate_ready"] is False


def test_multiple_reference_groups_and_uncompacted_reviews_restore_independently():
    raw = source()
    for index in range(3, 6):
        review = deepcopy(raw["trade_review_inputs"][0])
        review["review_ref"] = f"trade-review:{index}"
        review["facts"]["ledger"] = [str(index)]
        review["facts"]["later_research"] = {"group": "second" if index < 5 else "unique"}
        review["source_sha256"] = digest(review["facts"])
        raw["trade_review_inputs"].append(review)
    view = research_model_view(raw)
    assert len(view[TABLE]["values"]) == 2
    assert view["trade_review_inputs"][-1]["facts"]["later_research"] == {"group": "unique"}
    assert validate_trade_review_inputs(view) == raw["trade_review_inputs"]
