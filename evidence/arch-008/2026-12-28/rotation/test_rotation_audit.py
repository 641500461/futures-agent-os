"""Checks using synthetic ledgers only. The production scorer consumes no fixtures."""

from copy import deepcopy

import pytest

from rotation_audit import inspect_path, posting
from rotation_rules import CU, DAYS, PRIMARY, META, market, prior, PRODUCTS, RULES, PAIRS, TIERS
from rotation_eval import label, args, accounts, PAIRED
from rotation_walk import Panel
from spread_account import operate, metrics


def path():
    i = 80
    day = DAYS[i]
    s = prior.lots(CU, day)[0]
    px = market.minute(day, 660)
    leg = dict(
        reason="stop",
        start=px,
        end=px + 10,
        through=day,
        marks=[[-20000]],
        worst=-20000,
        costs=[[2000, 1900, 2001, 1901, 5000, 5000, 2]],
        thin=0,
        gap=0,
        tie=0,
        margin=4000000,
        trace=[[px + 10, -20000, px, 10000, px + 10]],
    )
    return i, dict(
        months=[s],
        cut=645,
        age=8,
        products=[CU],
        side=1,
        risk=260000,
        reserve=4000000,
        paths={"base": leg, "delay": "empty"},
    )


def test_signal_clock():
    i, e = path()
    raw = e["paths"]["base"]
    assert inspect_path(CU, i, e, "base", raw) == "stop"
    raw["start"] -= 5
    with pytest.raises(ValueError, match="SIGNAL_DELAY"):
        inspect_path(CU, i, e, "base", raw)


@pytest.mark.parametrize(
    "field,value,issue",
    [
        ("reason", "roll", "WRONG_ROLL"),
        ("reason", "time", "AGE"),
        ("marks", [[-19999]], "PRICE_UNIT"),
        ("end", 0, "SIGNAL_DELAY"),
        ("trace", [], "TRACE_SIZE"),
    ],
)
def test_wrong_contract_receipt(field, value, issue):
    i, e = path()
    leg = e["paths"]["base"]
    leg[field] = value
    with pytest.raises(ValueError, match=issue):
        inspect_path(CU, i, e, "base", leg)


def test_time_guard_delay():
    i, e = path()
    leg = e["paths"]["base"]
    leg["start"] += 15
    leg["end"] += 15
    assert inspect_path(CU, i, e, "delay", leg) == "stop"
    assert inspect_path(CU, i, e, "delay", "band") == "band"
    with pytest.raises(ValueError, match="MISSING_EXIT"):
        inspect_path(CU, i, e, "delay", "unresolved")


@pytest.mark.parametrize("case", ["base", "stress", "double", "delay", "combined", "thin", "legging"])
def test_funded_calendar_recalculation(case):
    i, e = path()
    x = Panel(DAYS[i : i + 2], {"B1": (e, None)})
    b = operate(x, case, "B1", 5000)
    m = metrics(b)
    raw = [{"B1": e}, None]
    assert posting(x.days, raw, {2021: ("B1", 5000)}, case, m) == b.net
    bad = deepcopy(m)
    bad["slip"] += 1
    with pytest.raises(ValueError, match="POST_COSTS"):
        posting(x.days, raw, {2021: ("B1", 5000)}, case, bad)


def test_no_changed_tiers_or_post_hoc_selection():
    for p in PRODUCTS:
        assert label(p) in accounts(p)
        o = args(p, label(p))
        assert o["tier"] == TIERS[p] and o["key"] == PRIMARY.get(p, "X")
        assert all({a, b} <= set(RULES[p]) for a, b in PAIRS[p])
    assert PAIRED == 2 * META["pairs"] == 102
    with pytest.raises(ValueError, match="REGISTERED"):
        args(CU, "B1-10000")
