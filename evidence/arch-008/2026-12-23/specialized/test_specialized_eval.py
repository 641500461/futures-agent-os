"""Screen, widening-window and diagnostic invariants. No strategy search."""

from __future__ import annotations

import pytest
from market_scope import prior
from specialized_eval import quantiles, choose, screen
from swing_statistics import lower_bound
from cashbook import operate
from entry_diagnostics import retry, attribute
from subbar_compare import revised
from test_weekly import sample, P, KEY


def test_resampling_matches_previous_calculation_including_tail():
    # Non-divisible lengths and many cash days.
    values = ([100, -43, 0, 0, 13, -40, 0] * 25) + [7, 0]
    for width in (10, 20):
        key = [3, 5, 8]
        v = quantiles(values, width, key, 2000)
        a = lower_bound(values, width, key, 140, 2000)
        b = lower_bound(values, width, key, 500, 2000)
        assert v["joint"] == b["corrected"] <= v["corrected"] == a["corrected"] <= v["low"] == a["low"]


def test_no_future_or_forced_choice():
    silent = [dict(day=day, events={}) for day in prior.dates()[0] if day < "2023"]
    q = choose(silent, P, 2023)
    assert q["choice"] is None and q["latest"] == "2022-12-30"
    with pytest.raises(ValueError, match="LOOKAHEAD"):
        choose(silent + [{"day": "2023-01-03", "events": {}}], P, 2023)


def test_no_action_is_not_positive_evidence():
    data = [dict(day=day, events={}) for day in prior.dates()[0]]
    book = operate(data, P, KEY)
    result = screen(P, "budget", KEY, {case: book for case in prior.CASES})
    assert not result["test"]["strong"] and not result["test"]["pre"] and not result["bounds"]
    assert result["metrics"]["base"]["n"] == 1446 and result["metrics"]["base"]["winrate"] is None


def test_retry_keeps_immutable_terms_and_never_bypasses_budget():
    data = sample(True)
    r = data[0]["events"][P][KEY]
    r["paths"]["base"] = "band"
    assert not operate(data, P, KEY).orders
    later = retry(data)
    assert len(operate(later, P, KEY).orders) == 1
    assert r["paths"]["base"] == "band"
    r["risk"] = prior.limit(prior.START) + 1
    assert not operate(retry(data), P, KEY).orders
    r["risk"] = 1
    r["paths"]["base"] = "unresolved"
    assert operate(retry(data), P, KEY).incomplete


def test_subbar_replacements_do_not_mutate_prior_records():
    data = sample(True)
    edit = dict(day=data[0]["day"], product=P, key=KEY, case="base", update="empty")
    changed = revised(data, [edit])
    assert not operate(changed, P, KEY).orders and operate(data, P, KEY).orders
    with pytest.raises(ValueError, match="DUPLICATE_EDIT"):
        revised(data, [edit, edit])
    with pytest.raises(ValueError, match="EDIT_OUTSIDE_SCOPE"):
        revised(data, [dict(edit, day="2022-03-30")])


def test_hold_and_flat_match_same_trade_only():
    data = sample(True)
    event = data[0]["events"][P][KEY]
    event["paths"]["flat"] = dict(event["paths"]["base"], through=data[0]["day"], marks=[[1000]])
    event["micro"] = [1, 1]
    data[1]["events"][P][KEY] = event
    result = attribute(data, P, KEY)
    assert result["signals"] == 2 and result["while_held"] == 1 and result["actionable"] == 1
    assert result["matched"] == result["micro"]["align"]["trades"] == 1
    assert result["diff"] == 3000 and result["benefit"] == 1
