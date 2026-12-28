"""Admission depends on unexpired commitments, never on planned future P&L."""

from copy import deepcopy
from types import SimpleNamespace
import pytest
from rotation_rules import DAYS, CU, HOG, PP, market
from rotation_capacity import run_book, audit, select
from spread_account import Panel
from test_rotation_breadth import sample


def order(p, first, end, marks, risk=100000):
    item = sample(p, 0, risk)
    raw = item["paths"]["base"]
    raw.update(
        start=market.minute(DAYS[first], 630),
        end=market.minute(DAYS[end], 885),
        through=DAYS[end],
        marks=[[x] for x in marks],
        worst=min(0, min(marks)),
    )
    return item


def books():
    return {
        CU: Panel(DAYS[:4], {"T0": [order(CU, 0, 2, [2000, -6000, 20000]), order(CU, 1, 2, [1000, 3000]), None, None]}),
        PP: Panel(DAYS[:4], {"T0": [None, order(PP, 1, 2, [-5000, 9000]), None, None]}),
        HOG: Panel(DAYS[:4], {"T0": [None, None, order(HOG, 2, 2, [9000]), order(HOG, 3, 3, [1000])]}),
    }


def run(x, n, cost="base"):
    b, f = run_book(x, tuple(x), "T0", "small", cost, n)
    assert audit(x, tuple(x), "T0", "small", cost, n, b) == len(b.orders)
    return b, f


def test_post_only_today_and_no_intraday_replacement():
    b, s = run(books(), 2)
    assert b.net == [1800, -11200, 28600, 600]
    assert b.orders[1].before == 100001800
    assert [q.products[0] for q in b.orders] == [CU, PP, HOG]
    assert s["dual"] == 2 and s["peak"] == 200000 and b.stages["full"] == 1
    c, _ = run(books(), 1)
    assert [t.begin for t in c.orders] == [0, 3]
    assert c.net == [1800, -6000, 19800, 600]


def test_independent_posting_detects_wrong_daily_cash():
    x = books()
    b, _ = run(x, 2)
    b.net[0] += 1
    b.net[1] -= 1
    with pytest.raises(ValueError, match="MIXED_BALANCE"):
        audit(x, tuple(x), "T0", "small", "base", 2, b)


def test_paid_losses_reduce_free_risk_before_new_signals():
    x = books()
    x[CU].tables["T0"][0]["risk"] = 400000
    x[CU].tables["T0"][0]["paths"]["base"]["marks"][0] = [-1000]
    b, q = run(x, 2)
    assert b.stages["residual"] == 2 and q["dual"] == 0
    x[PP].tables["T0"][1]["risk"] -= 100
    b, q = run(x, 2)
    assert q["dual"] == 2 and q["peak"] == 499900


def test_no_access_to_fill_before_selection():
    held = {CU: SimpleNamespace(risk=700000, reserve=95000000)}
    assert select({CU: None}, held, "fixed", "small", 2, 100000000) == "same"
    before = {HOG: dict(risk=200000, reserve=6000000, cut=615)}
    assert select(before, held, "fixed", "large", 2, 100000000) == "capital"
    earlier = {**before, PP: dict(risk=150001, reserve=1, cut=600)}
    assert select(earlier, held, "fixed", "small", 2, 100000000) == "capital"
    earlier[HOG]["reserve"] = 5000000
    assert select(earlier, held, "fixed", "small", 2, 100000000) == HOG


def test_missed_attempt_occupies_decision_not_position_and_repricing():
    x = books()
    x[CU].tables["T0"][0]["paths"]["base"] = "band"
    y = deepcopy(x)
    y[PP].tables["T0"][0] = order(PP, 0, 1, [12000, 1000], 150000)
    a, _ = run(x, 2)
    b, _ = run(y, 2)
    assert a.net == b.net and b.net[0] == 0
    c, _ = run(y, 2, "stress")
    assert c.cash == b.cash - len(c.orders) * 400


def test_same_day_closure_may_exceed_the_remaining_room_after_gap():
    x = books()
    x[CU].tables["T0"][0]["risk"] = 390000
    x[PP].tables["T0"][1]["paths"]["base"]["marks"] = [[-115000], [-1000]]
    b, q = run(x, 2)
    assert b.metric["breach"] == 0 and q["breach_left"] == 1
