"""Independent checks for aligned cash, delayed exits, drawdown and window integrity."""

import pytest
import reg_rules as r
import reg_book as book
import reg_states as states
import reg_eval as ev
import reg_compare as check
import reg_tail as tail
from reg_output import read_rows


@pytest.fixture(scope="module")
def effects():
    return r.read(check.OUT)


def test_all_pairs_cross_funding_equation(effects):
    counts = 0
    for kind, j, before, after in check.comparisons():
        for y in ev.PERIOD:
            for c in check.COSTS:
                v = effects[kind][j][str(y)][c]
                row = v["row"]
                assert (row["before"], row["after"]) == (before, after)
                assert row["delta"] == row["net"] - row["prior_net"]
                assert row["delta"] == sum(v["annual"].values()) == sum(change for _, _, change in v["months"])
                assert row["delta"] == row["gross_change"] - row["cost_change"]
                assert row["delta"] == row["exit_or_new_net"] + row["rescheduled"]
                assert row["delta"] == sum(t["delta"] for t in v["impacts"]["changes"])
                assert row["delta_dd"] == row["dd"] - row["prior_dd"]
                if kind in ("exit", "exit_if_veto"):
                    assert row["delta"] == row["same_entries"] + row["queue"]
                    assert all(p[2] <= p[1] for p in v["constant"]["trades"])
                if c in r.BOTH and y in r.STARTS:
                    assert len(v["bounds"]) == (3 if row["delta"] > 0 else 0)
                counts += 1
    assert counts == 1305


def test_complement_is_not_a_sum(effects):
    combined = effects["pair"]["PL2"]["2021"]["stress"]
    m = combined["row"]
    assert m["exit_or_new_net"] == 350300 and m["rescheduled"] == -26600
    assert m["old_lost"] == 1 and m["delta"] == 323700
    assert m["net"] == 1107500 and m["delta_dd"] == 71200
    assert m["outside_three"] == -172100
    assert (m["improved_months"], m["worse_months"], m["anchor_loss_months"]) == (1, 2, 7)
    assert m["on_losses"] == -55800
    assert all(v["low"] < 0 for v in combined["bounds"])
    assert not r.read(check.PLACEMENT)["passed"]
    for v in read_rows(tail.MONTHS):
        assert v["incumbent"] < 0 and v["combined"] == v["incumbent"] + v["change"]


def test_budget_exit_dates_not_counted_as_independent_events():
    all_rows = [v for v in read_rows(tail.TABLE) if v["case"] != "reverse"]
    assert {(v["contract"], v["exit"][:10]) for v in all_rows} == {
        ("DCE.pp2505", "2025-04-07"),
        ("DCE.pp2605", "2026-03-16"),
    }
    for v in all_rows:
        assert v["gap"] == 1 and v["reason"] == "stop"
        assert v["planned"] <= v["cap"] < -v["net"] and v["excess"] == -v["net"] - v["cap"]
    pl = [
        v
        for v in all_rows
        if v["account"] == "PL2" and v["method"] == "standard" and v["restart"] == 2021 and v["case"].endswith("stress")
    ]
    assert sorted(v["net"] for v in pl) == [-161900, -152400]
    assert all(v["through"] == "2026-03-17" and v["exit"] == "2026-03-16T21:00" for v in pl)


def test_filtered_accounts_independent_of_original_fill_attribution(effects):
    groups = r.read(states.OUT)
    assert len(book.SEGMENTS) == 12
    for axis, keys in book.STATES.items():
        for y in ev.PERIOD:
            for c in check.COSTS:
                v = groups[str(y)][c]
                assert sum(v[k]["delta"] for k in keys) == v["all"]["delta"]
                assert effects["copper"]["all"][str(y)][c]["row"]["delta"] == v["all"]["delta"]
    for v in read_rows(states.TABLE):
        k = v["rule"] + "-" + v["group"]
        prior = effects["copper"][v["group"]][str(v["restart"])][v["cost"]]["row"]
        assert v["rebook_net"] == prior["prior_net" if k.startswith("C05") else "net"]
