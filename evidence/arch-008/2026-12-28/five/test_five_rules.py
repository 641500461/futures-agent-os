"""Synthetic boundary cases only. Dates and prices here are not market evidence."""

from copy import deepcopy
from fractions import Fraction

import pytest

from five_rules import (
    YEARS,
    CU,
    PP,
    HOG,
    CF,
    Y,
    PRIMARY,
    PRODUCTS,
    PEERS,
    PAIRS,
    IDEAS,
    decide,
    old,
    strength,
)
from five_book import accounts, TRAIN_CASES
from five_train import choose, decide_year, score


def facts(**kw):
    z = dict(
        am=1,
        net=1,
        move20=1,
        week=1,
        strong=True,
        level=1,
        swing=-1,
        first=True,
        breakout=1,
        narrow=True,
        pre="7777",
        post="77777",
        failed=0,
        positive=[1],
        curve=dict(level=1, slope5=1, slope20=1, pos=5, neg=0),
    )
    z.update(kw)
    return z


def extra(**kw):
    return dict(dict(residual=1, significant=True, level24=1, failed=1, nr=True), **kw)


def test_prespecified_universe():
    assert tuple(IDEAS) == PRODUCTS and tuple(PRIMARY) == PRODUCTS
    assert sum(map(len, IDEAS.values())) == 43
    assert len(set(accounts())) == 71
    assert sum(map(len, PAIRS.values())) == 35


@pytest.mark.parametrize("post", ["77777", "-7777", "!7777", "00007", "00000"])
def test_curve_has_priority_without_waiting_for_a_retest(post):
    votes = decide(PP, facts(post=post), {})
    assert (votes["PW"].leg, votes["PW"].cut, votes["PW"].exit) == ("P5", 600, "lock")
    assert votes["PM"].age == 20


def test_retest_only_after_confirmation_and_no_curve_headwind():
    z = facts(week=-1, post="06017")
    a = decide(PP, z, {})
    assert "P5" not in a and a["PW"].exit == "fade" and a["PW"].age == 8
    assert a["PW"].cut == 690 and old.entry(a["PW"].cut) == 810
    z["curve"].update(level=-1, slope5=-1)
    assert "PV" not in decide(PP, z, {}) and "B2" in decide(PP, z, {})
    z["curve"]["slope5"] = 0
    assert "PV" in decide(PP, z, {})


def test_broken_or_missing_quarter_invalidates_retest():
    for v in ("!", "-"):
        a = decide(PP, facts(post="01" + v + "77", week=-1), {})
        assert "PW" not in a and "B2" not in a


def test_copper_signals_do_not_depend_on_fill_or_later_quarter():
    z = facts(post="77000")
    q = deepcopy(z)
    q["post"] = "7!!!!"
    assert decide(CU, z, {}) == decide(CU, q, {})
    x = decide(CU, z, {})
    assert x["B2"].cut == 615 and x["CZ"].cut == 600 and x["CZ"].exit == "protected"


@pytest.mark.parametrize("p", [HOG, CF, Y])
def test_signed_peer_votes(p):
    common = {HOG: "HA", CF: "FA", Y: "YA"}[p]
    assert decide(p, facts(), extra())[common].side == 1
    assert common not in decide(p, facts(), extra(residual=-1))
    assert common not in decide(p, facts(), extra(significant=False))
    assert common not in decide(p, facts(first=False), extra())


def test_weak_and_strong_take_distinct_branches():
    assert decide(HOG, facts(strong=False), extra(residual=-1))["HC"].leg == "reversal"
    assert "HC" not in decide(HOG, facts(), extra(residual=-1))
    assert "HC" not in decide(HOG, facts(strong=False), extra(failed=-1))
    assert decide(Y, facts(), extra())["YD"].leg == "trend"
    assert "YD" not in decide(Y, facts(week=-1), extra())
    assert decide(Y, facts(strong=False), extra())["YD"].age == 8


def test_cotton_no_trade_when_arms_conflict():
    z = facts(net=-1)
    arms = decide(CF, z, extra(residual=-1, level24=-1))
    assert arms["FA"].side == -1 and arms["B0"].side == 1 and "FC" not in arms
    assert decide(CF, facts(), extra())["FC"].age == 20
    assert decide(CF, facts(first=False), extra())["FC"].age == 8


@pytest.mark.parametrize("p", [CF, HOG, Y])
def test_return_cutoff(p):
    q = {market: [(i * i * (j + 1)) % 41 - 17 for i in range(150)] for j, market in enumerate((p, *PEERS[p]))}
    n = strength(q, p, 125)
    assert n is not None
    for seq in q.values():
        seq[125:] = [10**12] * 25
    assert strength(q, p, 125) == n
    q[p][124] = None
    assert strength(q, p, 125) is None and strength(q, p, 115) is None


def history_inputs():
    return {
        c: dict(trades=10, recent=1, ex1=50000, dd=0, breach=0, margin_call=0, over_cap=0, incomplete=False)
        for c in TRAIN_CASES
    }


@pytest.mark.parametrize(
    "key,val",
    [
        ("trades", 9),
        ("recent", 0),
        ("ex1", 0),
        ("margin_call", 1),
        ("over_cap", 1),
        ("breach", 1),
        ("incomplete", True),
    ],
)
def test_annual_rejection(key, val):
    a = history_inputs()
    a["base"][key] = val
    assert score(a) is None
    assert choose({"A": a})["key"] is None


def test_pessimistic_score_and_tie():
    a = history_inputs()
    a["delay"]["ex1"] = 10000
    a["combined"]["dd"] = 200000
    assert score(a) == Fraction(1, 20)
    assert choose({"Z": a, "A": a})["key"] == "A"
    a["combined"]["breach"] = 1
    assert choose({"A": a})["key"] is None
    assert YEARS[2] == 2023
    with pytest.raises(ValueError, match="EVALUATION_YEAR"):
        decide_year(2022, [])
