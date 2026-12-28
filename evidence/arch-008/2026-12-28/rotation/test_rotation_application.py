"""Instrument budgets, same period controls and dated costs."""

from copy import deepcopy
import pytest

from rotation_application import schedule, compare_singleton, adjusted, cost_effect
from rotation_rules import PP, HOG, CU, DAYS, TIERS
from rotation_breadth import compete, select
from spread_account import Panel, operate
from test_rotation_breadth import sample, table


def test_each_limit_is_applied_before_priority():
    plans = [(PP, 600, 150001, 0), (HOG, 600, 550000, 0), (CU, 615, 100000, 0)]
    assert select(plans, 100000000, "small") == (PP, 1)
    assert select(plans, 100000000, "small", TIERS) == (HOG, 1)
    assert select(plans, 52000000, "large", TIERS) == (CU, 1)
    with pytest.raises(KeyError):
        select(plans, 100000000, "small", {HOG: 10000})


def test_recompute_equity_without_reallocating_unused_budget():
    one = sample(HOG, -25000, risk=500001)
    two = sample(PP, 5000, risk=150000)
    two["paths"]["base"]["through"] = DAYS[1]
    inputs = {HOG: table([one, None]), PP: table([None, two])}
    book, info = compete(inputs, (HOG, PP), "T0", "small", "base", limits=TIERS)
    assert book.orders[0].cap == 1000000 and info["executed"] == {HOG: 1}
    assert book.stages["unfunded"] == 1


def test_reset_and_local_years_retain_their_own_start_dates():
    x = Panel(
        ("2022-12-20", "2023-01-03", "2024-01-05", "2025-05-06", "2026-05-06"),
        {"B1": [1, 2, 3, 4, 5], "C1": [6, 7, 8, 9, 10]},
    )
    fixed, keys = schedule(x, CU, "fixed")
    recent, recent_keys = schedule(x, CU, "recent")
    current = {2023: ("C1", 5000), 2024: None, 2025: ("B1", 5000), 2026: None}
    walk, walk_keys = schedule(x, CU, "walk", current)
    assert fixed.days == x.days and keys == ("B1",) * 5
    assert recent.days == walk.days == x.days[1:] and recent_keys == keys[1:]
    assert walk_keys == ("C1", None, "B1", None)
    assert walk.tables["walk"] == (7, None, 4, None)
    with pytest.raises(ValueError, match="PRODUCT_RISK"):
        schedule(x, CU, "walk", {**current, 2023: ("C1", 10000)})


@pytest.mark.parametrize("case", ["base", "stress"])
def test_singleton_uses_identical_cost_and_path(case):
    a = sample(CU, 22000)
    x = Panel(DAYS[:1], {"B1": (a,)})
    single, _ = schedule(x, CU, "fixed")
    compare_singleton(x, CU, "fixed", single, case)
    corrupted = deepcopy(single)
    corrupted.tables["fixed"][0]["paths"]["base"]["costs"][0][4] += 100
    with pytest.raises(ValueError, match="MATCH_SINGLES"):
        compare_singleton(x, CU, "fixed", corrupted, case)


@pytest.mark.parametrize("case,change", [("base", -200), ("stress", -400)])
def test_dated_costs_do_not_change_the_plan(case, change):
    day = "2021-06-28"
    event = sample(HOG, 20000)
    event["paths"]["base"]["through"] = day
    before = deepcopy(event)
    dated = adjusted(HOG, day, event)
    assert before == event and dated["risk"] == event["risk"]
    base, other = [operate(Panel((day,), {"T1": (e,)}), case, "T1", 10000) for e in (event, dated)]
    m = cost_effect(HOG, base, other, case)
    assert m["fixed"] == m["delta"] == change and m["changed"] == 1
