"""The expanded local simulation goes to Strategy with derived input."""

from dataclasses import asdict, replace
import json

import pytest

from test_arch_003_experts import MemoryJournal, Transport
from test_arch_008_strategy_data_graph import graph
from futures_agent_os.agent_orchestration.arch_experts import ExpertShadowCoordinator


NEW = (
    "CZCE.CF701",
    "DCE.C2701",
    "DCE.M2701",
    "DCE.PP2701",
    "DCE.Y2705",
    "SHFE.AU2702",
    "SHFE.CU2701",
    "SHFE.FU2701",
)


def configured_graph(tmp_path, instrument, transport):
    old, snapshot, now, _ = graph(tmp_path, transport)
    scope = "main-lh-i-simulation"
    snapshot.update(instrument=instrument, decision_scope=scope)
    for name in ("portfolio_facts", "risk_facts"):
        snapshot[name]["decision_scope"] = scope
    installed = json.loads(old.registry.path.read_text())
    installed["activation"]["decision_scope"] = scope
    old.registry.path.write_text(json.dumps(installed))
    template = old.strategy_data_registry.contracts[0]
    contract = replace(template, instrument=instrument, decision_scope=scope)
    policy = {
        **old.execution_policy,
        "scope": "TEN_CONTRACT_LOCAL_SIMULATION_ONLY",
        "direct_strategy_instruments": list(NEW),
        "strategy_data_contracts": [asdict(contract)],
    }
    snapshots = snapshot["research_fields"]["quotes"]
    snapshots["instrument"] = instrument
    book = dict(bid_price="9123", ask_price="9124", bid_size="92", ask_size="21", opaque="private_sentinel")
    snapshot["quote_records"] = [book]
    snapshot["research_quote_window"] = {"records": [{**book, "bid_price": "9119", "ask_price": "9120"}, book]}
    snapshot["proposal_reference_inputs"] = {
        "governed_simulation": {
            "rule_binding": {
                "parameters": {
                    "fees": {"open": {"basis": "CNY_PER_LOT", "value": "2"}},
                    "tick_size": "1",
                    "multiplier": "5",
                }
            },
            "quote_basis": book,
        }
    }
    owner = ExpertShadowCoordinator(old.registry, transport, None, policy)
    return owner, snapshot, now, contract.binding


@pytest.mark.parametrize("instrument", NEW)
def test_qualified_market_proposes_and_passes_existing_independent_review(tmp_path, instrument):
    transport = Transport(change={"main_select": {"decision": "NO_TRADE", "roles": []}})
    owner, snapshot, now, binding = configured_graph(tmp_path, instrument, transport)
    result = owner.run(snapshot, now, MemoryJournal(), "expanded-fixture")
    assert result["candidate_ready"], result.get("failure_code")
    assert result["research_binding"] == binding
    assert transport.calls == ["strategy", "pre_trade_critic", "portfolio", "risk_analyst", "main_synthesize"]
    for inputs in transport.inputs.values():
        view = inputs["snapshot"]
        assert view["instrument"] == instrument
        assert view["local_market_summary"]["reference_price_region"] == ["9120", "9130"]
        assert view["local_market_summary"]["current_book_bias"] == "BUY_HEAVY"
        # Even a sparse fixture must convey the limits of the observations.
        assert view["window_evidence"]["persistence_status"] == "INSUFFICIENT_SAMPLES"
        assert view["review_facts"]["account_exposure"]["position_count"] is None
        assert view["review_facts"]["protection"]["guaranteed_fill"] is False
        assert not {"quote_records", "research_quote_window", "proposal_reference_inputs"} & view.keys()
        assert "private_sentinel" not in json.dumps(inputs)
    assert "main_select" not in result["learning_consumption"]


def test_same_qualified_facts_reach_all_direct_review_roles_and_stay_bound(tmp_path):
    from copy import deepcopy

    from test_simulation_review_facts import snapshot as account_fixture
    from test_simulation_window_evidence import snapshot as window_fixture
    from futures_agent_os.agent_orchestration.arch_shadow import digest
    from futures_agent_os.agent_orchestration.research_model_view import simulation_model_summary

    transport = Transport()
    owner, data, now, _ = configured_graph(tmp_path, "DCE.C2701", transport)
    # The fixture coordinator has a distinct qualification clock. Verify the
    # derived view separately on valid, co-timed account and book facts.
    frozen = {**account_fixture(), **window_fixture(n=6)}
    for name in ("risk_facts", "portfolio_facts"):
        for field in ("as_of", "available_at"):
            frozen[name][field] = frozen["snapshot_at"]
    before = deepcopy(frozen)
    view = simulation_model_summary(frozen, full_snapshot_ref=digest(frozen))
    assert frozen == before
    assert view["review_facts"]["account_exposure"]["position_count"] == 1
    assert view["review_facts"]["account_exposure"]["pending_order_count"] == 1
    assert view["window_evidence"]["statistics"]["both_sides_one_lot_samples"] == 6
    assert view["full_snapshot_ref"] == digest(frozen)
    assert "PRIVATE_" not in json.dumps(view)

    journal = MemoryJournal()
    original = owner.run(data, now, journal, "review-fixture")
    assert original["candidate_ready"]
    calls = len(transport.calls)
    repeated = owner.run(data, now, journal, "review-fixture")
    assert repeated["candidate_ready"] and len(transport.calls) == calls
    assert len({digest(request["snapshot"]) for request in transport.inputs.values()}) == 1
    assert all("review_facts" in request["snapshot"] for request in transport.inputs.values())
    assert all("window_evidence" in request["snapshot"] for request in transport.inputs.values())


@pytest.mark.parametrize("blocked", ["missing_quotes", "critic"])
def test_direct_scan_does_not_waive_input_or_critic(tmp_path, blocked):
    transport = Transport(change={"pre_trade_critic": {"critic_verdict": "REJECT"}} if blocked == "critic" else {})
    owner, snapshot, now, _ = configured_graph(tmp_path, NEW[0], transport)
    if blocked == "missing_quotes":
        snapshot["research_fields"]["quotes"]["sample_times"] = []
    result = owner.run(snapshot, now, MemoryJournal(), "blocked-fixture")
    assert result["candidate_ready"] is False
    assert "main_select" not in transport.calls
    assert ("pre_trade_critic" in transport.calls) is (blocked == "critic")
    assert "portfolio" not in transport.calls


def test_bundle_preparation_preserves_lh_strategy_and_existing_authority(tmp_path):
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    from test_arch_007_full_phase import registry

    root = Path(__file__).resolve().parents[2]
    spec = spec_from_file_location("ten_prepare", root / "scripts/prepare_simulation_universe.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    old, _, now, _ = graph(tmp_path, Transport())
    full = registry(tmp_path, now)
    policy_path = tmp_path / "execution-policy.json"
    policy = json.loads((root / "tests/fixtures/arch008-strategy-data-policy.json").read_text())
    policy["lh_deterministic_entry"] = {"version": "preserved-fixture"}
    policy_path.write_text(json.dumps(policy))
    config = {
        "schema_version": "arch007-installed-runtime/2",
        "account_id": "isolated-account",
        "decision_scope": "main-lh-i-simulation",
        "strategy_ref": "grok-bot-discretionary-v1",
        "instruments": ["DCE.LH2701", "DCE.I2701"],
        "real_routing_enabled": False,
        "binding_version": 14,
        "mandate_version": 1,
        "execution_policy": str(policy_path),
        "expert_registry": str(old.registry.path),
        "full_phase_registry": str(full),
    }
    installed = tmp_path / "installed.json"
    installed.write_text(json.dumps(config))
    out = tmp_path / "inactive"
    watchlist = root / "evidence/arch-008/2026-12-09/diversified-universe/monitor-config-candidate.json"
    candidate = module.prepare(installed, watchlist, out, qualification_ref="fixture:review")
    assert candidate["account_id"] == config["account_id"]
    assert candidate["instruments"] == [*config["instruments"], *sorted(NEW)]
    assert (candidate["binding_version"], candidate["mandate_version"]) == (15, 2)
    assert candidate["real_routing_enabled"] is False
    assert json.loads(installed.read_text()) == config
    staged = json.loads((out / "execution-policy.json").read_text())
    assert staged["lh_deterministic_entry"] == policy["lh_deterministic_entry"]
    assert staged["strategy_data_contracts"][:2] == policy["strategy_data_contracts"]
    assert "activation" not in json.loads((out / "experts.json").read_text())
    assert "activation" not in json.loads((out / "full.json").read_text())


def test_model_strategy_receives_format_facts_before_hash_and_retains_replay(tmp_path):
    transport = Transport()
    owner, snapshot, now, _ = configured_graph(tmp_path, NEW[0], transport)
    journal = MemoryJournal()
    first = owner.run(snapshot, now, journal, "format-facts")
    facts = transport.inputs["strategy"]["strategy_intent_contract"]
    assert facts["candidate_max_loss"]["quantity_basis"] == "PER_LOT"
    assert facts["candidate_max_loss"]["currency"] == "CNY"
    assert "never guess" in facts["candidate_max_loss"]["support"]
    assert facts["explanation_fields"] == ["strategy_intent.target_risk", "claims"]
    assert "DEFER" in facts["unavailable_action"]
    assert all("strategy_intent_contract" not in value for key, value in transport.inputs.items() if key != "strategy")
    assert first["candidate_ready"]
    calls = len(transport.calls)
    again = owner.run(snapshot, now, journal, "format-facts")
    assert again["candidate_ready"] and len(transport.calls) == calls
    assert again["traces"]["strategy"]["checkpoint_reused"]


@pytest.mark.parametrize("amount", ["120.50", "0.01", "999"])
def test_supported_decimal_proposal_keeps_mandatory_reviews(tmp_path, amount):
    intent = dict(
        thesis="fixture",
        invalidation="break",
        target_risk="calculation in explanation",
        exit_intent="exit",
        stop_condition="below structure",
        max_loss=amount,
    )
    transport = Transport(change={"strategy": {"strategy_intent": intent}})
    owner, snapshot, now, _ = configured_graph(tmp_path, NEW[0], transport)
    result = owner.run(snapshot, now, MemoryJournal(), "valid-amount")
    assert result["candidate_ready"]
    assert result["traces"]["strategy"]["output"]["strategy_intent"]["max_loss"] == amount
    assert {"pre_trade_critic", "portfolio", "risk_analyst"} <= set(transport.calls)


@pytest.mark.parametrize("amount", ["About 120 CNY per lot", "NaN", "Infinity", "0", "-1"])
def test_invalid_max_loss_retains_receipt_and_specific_failure_without_coercion(tmp_path, amount):
    intent = dict(
        thesis="fixture",
        invalidation="break",
        target_risk="120.50 CNY from supplied costs",
        exit_intent="exit",
        stop_condition="below structure",
        max_loss=amount,
    )
    transport = Transport(change={"strategy": {"strategy_intent": intent}})
    owner, snapshot, now, _ = configured_graph(tmp_path, NEW[0], transport)
    result = owner.run(snapshot, now, MemoryJournal(), "invalid-amount")
    trace = result["traces"]["strategy"]
    assert trace["status"] == "DEFERRED" and trace["failure_code"] == "ValueError"
    assert trace["validation_failure"]["code"] == "STRATEGY_MAX_LOSS_INVALID"
    assert trace["validation_failure"]["field"] == "strategy_intent.max_loss"
    raw = json.loads(trace["provider_receipt"]["final_texts"][0])
    assert raw["strategy_intent"]["max_loss"] == amount
    assert not result["candidate_ready"]
    assert "pre_trade_critic" not in transport.calls


def test_format_facts_remain_scoped_and_do_not_mutate_archived_input():
    from futures_agent_os.agent_orchestration.arch_experts import strategy_intent_contract_input

    archived = {"snapshot": {"instrument": NEW[0]}}
    snapshot = {"instrument": NEW[0], "decision_scope": "main-lh-i-simulation"}
    policy = {"scope": "TEN_CONTRACT_LOCAL_SIMULATION_ONLY"}
    assert "strategy_intent_contract" in strategy_intent_contract_input(archived, snapshot, policy)
    assert "strategy_intent_contract" not in archived
    assert strategy_intent_contract_input(archived, {**snapshot, "instrument": "OTHER"}, policy) == archived
    assert strategy_intent_contract_input(archived, {**snapshot, "decision_scope": "other"}, policy) == archived
    assert strategy_intent_contract_input(archived, snapshot, {}) == archived
