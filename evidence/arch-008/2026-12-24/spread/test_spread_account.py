"""Synthetic matched, cost and no-lookahead properties. Values in fen."""

from types import SimpleNamespace
import pytest

from spread_source import DAYS, START
from spread_account import Panel, matched, metrics, operate, reprice, selection, scenario, TRAIN_CASES


def offer(i, marks, risk=95000, reserve=100000):
    leg = dict(
        start=i * 1440 + 630,
        end=(i + len(marks) - 1) * 1440 + 700,
        through=DAYS[i + len(marks) - 1],
        reason="stop",
        marks=[[u] for u in marks],
        thin=0,
        margin=550000,
        worst=min(*marks, 0),
        costs=[[300, 200, 310, 210, 500, 500, 2]],
        gap=0,
        tie=0,
    )
    return dict(
        risk=risk,
        reserve=reserve,
        products=["DCE.pp"],
        months=["DCE.pp2105"],
        side=1,
        paths=dict(base=leg, delay=leg, reverse=leg, shorter=leg, longer=leg, quarter=leg),
    )


def test_causes_and_counterfactual_attribution():
    ob = [offer(0, [45000, 65000], 130000), offer(1, [20000]), offer(2, [-11000]), None, False]
    series = Panel(DAYS[: len(ob)], {"Q1": tuple(ob)})
    journal = []
    low = operate(series, "base", "Q1", 1000, journal=journal)
    high = operate(series, "base", "Q1", 1500)
    assert [v[2] for v in journal] == ["budget", "trades", "trades"]
    assert high.held_signals == 1 and high.signals == 3 and high.metric["trades"] == 2
    assert low.cash == START + 6000 and high.cash == START + 96000
    changes = matched(low, high)
    assert (changes["kept"], changes["added"], changes["displaced"]) == (1, 1, 1)
    assert changes["delta"] == 90000 and changes["added_net"] == 108500 and changes["displaced_net"] == 18500
    assert high.orders[-1].cap == 150000 and high.metric["annual"] == {"2021": 96000}
    assert sum(high.net) == metrics(high)["net"] and high.metric["overnight_trades"] == 1


def test_cost_accounting_and_second_leg_extremes():
    item = offer(0, [36000])["paths"]["base"]
    book = SimpleNamespace(**item)
    assert reprice(book, "base").net == 34500
    assert reprice(book, "stress").net == 32960
    assert reprice(book, "double").net == 33480
    assert reprice(book, "legging") == reprice(book, "base")
    item["marks"][0].append(-10000)
    item["costs"].append([20, 50, 19, 53, 1000, 1000, 4])
    item["impact"] = [20000, 18000, 25, 47]
    assert reprice(book, "base").net == 22430
    assert reprice(book, "combined").net == 26000 - 6000 - 1040 - 288
    stressed = reprice(SimpleNamespace(**item), "legging")
    assert stressed.net == 22430 - 38002 and stressed.slip_in == 21500 and stressed.slip_out == 19500
    assert scenario("combined") == "delay" and scenario("stress") == "base"


def test_failure_stops_account_even_across_other_signals():
    frozen = dict(risk=2000, reserve=100000, paths=dict(base="unresolved"))
    fake = {"risk": 200, "reserve": 10}
    book = operate(Panel(DAYS[:2], {"P1": [frozen, fake]}), "base", "P1", 1000)
    assert book.incomplete and book.stages == dict(unresolved=1, halted=1)
    assert book.metric["net"] == 0 and book.metric["incomplete"] and not book.orders


def test_no_outcomes_before_funding_and_dynamic_equity():
    loss = offer(0, [-101000])
    plan = [loss, {"risk": 100000, "reserve": 200}, {"risk": 10, "reserve": START}]
    book = operate(Panel(DAYS[:3], {"T2": plan}), "base", "T2", 1000)
    assert book.stages == dict(trades=1, budget=1, capital=1)
    assert book.metric["breach"] == 1 and book.metric["excess"] == 2500
    with pytest.raises(ValueError, match="SCENARIO"):
        operate(Panel(DAYS[:3], {"T2": plan}), "unknown", "T2", 1000)


def test_walk_restriction_and_stable_ties():
    class Future:
        def __bool__(self):
            raise AssertionError("later year read")

    ix = next(i for i, d in enumerate(DAYS) if d.startswith("2022"))
    panel = Panel((DAYS[0], DAYS[ix]), {"T1": (offer(0, [10000]), Future())})
    earlier = operate(panel, "stress", "T1", 3000, through=2021)
    assert earlier.metric["trades"] == 1 and earlier.days[-1] == DAYS[0]
    ok = dict(ex1=5000, trades=10, dd=50000, breach=0, over_cap=0, margin_call=0, incomplete=False)
    sample = {c: ok for c in TRAIN_CASES}
    train = {("Q2", 5000): sample, ("P3", 5000): sample, ("Q4", 1500): sample}
    assert selection(train) == (("Q4", 1500), 0.05, 3)
    del train["Q4", 1500]
    assert selection(train)[0] == ("P3", 5000)
    for fail in (dict(ex1=0), dict(incomplete=True), dict(breach=1), dict(margin_call=1)):
        assert selection({("P3", 5000): {**sample, "delay": {**ok, **fail}}}) == (None, None, 0)
