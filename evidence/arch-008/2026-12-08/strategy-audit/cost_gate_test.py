"""Paired gate isolation, exact previous replay and independent cost arithmetic."""

from copy import deepcopy
from decimal import Decimal as D
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("single_cost_gate", Path(__file__).with_name("cost_gate_audit.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


@pytest.fixture(scope="module")
def data():
    return m.run()


def test_variant_only_changes_cost_blocker_and_status_without_mutating_original():
    frozen, base, _, _, _ = m.load()
    original = deepcopy(base)
    variant, changes = m.changed_gate(base, frozen)
    assert base == original
    assert len(changes) == 8 and m.describe(variant)["statuses"]["CONDITIONAL_WATCH"] == 47
    for before, after in zip(base["rows"], variant["rows"]):
        assert {k: v for k, v in before.items() if k != "setups"} == {k: v for k, v in after.items() if k != "setups"}
        for b, a in zip(before["setups"], after["setups"]):
            assert {k: v for k, v in b.items() if k not in ("status", "blockers")} == {
                k: v for k, v in a.items() if k not in ("status", "blockers")
            }
            assert [x for x in b["blockers"] if x != m.BLOCKER] == [x for x in a["blockers"] if x != m.BLOCKER]
            assert set(a["blockers"]) <= set(b["blockers"])


def test_removing_cost_blocker_cannot_remove_other_blockers():
    frozen, base, _, _, _ = m.load()
    _, changes = m.changed_gate(base, frozen)
    target = changes[0]
    branch = next(
        s
        for r in base["rows"]
        if r["run_id"] == target["run_id"]
        for s in r["setups"]
        if s["direction"] == target["direction"]
    )
    branch["blockers"].append("TRIGGER_ALREADY_PASSED_AT_DECISION_NO_CHASING")
    variant, _ = m.changed_gate(base, frozen)
    after = next(
        s
        for r in variant["rows"]
        if r["run_id"] == target["run_id"]
        for s in r["setups"]
        if s["direction"] == target["direction"]
    )
    assert after["blockers"] == ["TRIGGER_ALREADY_PASSED_AT_DECISION_NO_CHASING"]
    assert after["status"] == "REJECTED"


def test_baseline_replay_and_common_paths_stay_identical(data):
    for coverage, pair in data["paired_diagnostics"].items():
        base = {(r["run_id"], r["direction"], r["arm"]): r for r in pair["baseline"]["rows"]}
        assert len(base) == 78
        for r in pair["variant"]["rows"]:
            if not r["added_by_gate_variant"]:
                assert r == base[(r["run_id"], r["direction"], r["arm"])], coverage
    assert data["baseline_generation"]["statuses"] == {"CONDITIONAL_WATCH": 39, "REJECTED": 29}
    assert data["variant_generation"]["blocker_counts"] == {
        "NO_OBSERVED_TARGET_BEYOND_ENTRY": 16,
        "TARGET_DOES_NOT_COVER_STRESSED_COSTS": 16,
        "TRIGGER_ALREADY_PASSED_AT_DECISION_NO_CHASING": 7,
    }


def test_only_one_unique_added_sparse_path_and_strict_stays_unknown(data):
    sparse = data["paired_diagnostics"]["sparse_sensitivity"]["variant"]
    rows = [r for r in sparse["rows"] if r["added_by_gate_variant"] and r["status"].startswith("RESOLVED")]
    assert len(rows) == 2
    assert {r["run_id"] for r in rows} == {"94fcf0a3-d161-5580-8ccf-b2570d8ef246"}
    assert {r["arm"] for r in rows} == {"workflow_finished", "snapshot_plus_180_seconds"}
    assert len({(r["entry_at"], r["exit_at"], r["displayed_entry"], r["displayed_exit"]) for r in rows}) == 1
    for r in rows:
        assert r["exit_kind"] == "STOP"
        assert r["same_path_cost_pair"]["actual_spread_and_fees_net_cny"] == "-462.544000"
        assert r["same_path_cost_pair"]["plus_one_adverse_tick_each_leg_net_cny"] == "-622.544000"
    strict = data["paired_diagnostics"]["strict"]["variant"]["added_branch_statuses"]
    assert all(v == {"NO_ENTRY": 7, "UNRESOLVED": 1} for v in strict.values())


def independent_net(params, entry, exit_price, direction, stress):
    sign = D(1) if direction == "LONG" else D(-1)
    tick, mult = D(params["tick_size"]), D(params["multiplier"])
    adjusted_entry = entry + sign * stress * tick
    adjusted_exit = exit_price - sign * stress * tick
    total = D(0)
    for field, price in [("open", adjusted_entry), ("close_today", adjusted_exit)]:
        fee = params["fees"][field]
        total += D(fee["value"]) * (price * mult if fee["basis"] == "NOTIONAL_RATE" else 1)
    return sign * (adjusted_exit - adjusted_entry) * mult - total


def test_cost_pairs_use_same_displayed_prices_and_original_stressed_initial_risk(data):
    frozen, _, _, _, _ = m.load()
    runs = {r["run_id"]: r for r in frozen["runs"]}
    for coverage, pair in data["paired_diagnostics"].items():
        for arm in ("baseline", "variant"):
            for r in pair[arm]["rows"]:
                if not r["status"].startswith("RESOLVED"):
                    assert "same_path_cost_pair" not in r
                    continue
                params = runs[r["run_id"]]["snapshot"]["proposal_reference_inputs"]["governed_simulation"][
                    "rule_binding"
                ]["parameters"]
                entry, exit_price = D(r["displayed_entry"]), D(r["displayed_exit"])
                c = r["same_path_cost_pair"]
                assert D(c["actual_spread_and_fees_net_cny"]) == independent_net(
                    params, entry, exit_price, r["direction"], 0
                )
                assert D(c["plus_one_adverse_tick_each_leg_net_cny"]) == independent_net(
                    params, entry, exit_price, r["direction"], 1
                )
                setup = next(
                    s
                    for v in m.load()[1]["rows"]
                    if v["run_id"] == r["run_id"]
                    for s in v["setups"]
                    if s["direction"] == r["direction"]
                )
                assert D(r["stressed_initial_loss_cny"]) == -independent_net(
                    params, entry, D(setup["stop"]), r["direction"], 1
                )
                assert c["retrospective_mark"] == (r["status"] == "RESOLVED_RETROSPECTIVE_CLOSE_MARK")


def test_no_cost_pair_turns_retrospective_mark_into_executable_result(data):
    rows = data["paired_diagnostics"]["sparse_sensitivity"]["baseline"]["rows"]
    unique = {r["run_id"]: r for r in rows if r["status"].startswith("RESOLVED")}
    assert len(unique) == 4
    for r in unique.values():
        zero = D(r["same_path_cost_pair"]["actual_spread_and_fees_net_cny"])
        if r["status"] == "RESOLVED_RETROSPECTIVE_CLOSE_MARK":
            assert zero == D("97.408000") and r["same_path_cost_pair"]["retrospective_mark"]
        else:
            assert zero < 0
