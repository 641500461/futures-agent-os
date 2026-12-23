from collections import Counter
import pytest
from swing_base import START, PRODUCTS, SCOPES, CASES, limit
from swing_book import operate, price, summary, agreement, Frame
from swing_fit import elsewhere, ranked, training, fit, schedule_of, TARGETS
from swing_rules import POOLS, CORE
from swing_paths import event_id
from test_swing_paths import P, S, DAYS, run


def frames(key="pivot", risk=4500, orders=None):
    result = []
    for i, d in enumerate(DAYS):
        leg = run()._replace(marks=[1000, -2000, 2500], worst=-1000)
        q = {event_id("wave", side, opt): leg for side in (1, -1) for opt in ("base", "delay", "shorter", "longer")}
        yes = (orders is None and i == 0) or (orders is not None and i in orders)
        result.append(Frame(d, 2024, S, {key: 1} if yes else {}, {"wave": (risk, 500000)}, q, True))
    return result


@pytest.mark.parametrize("scope", SCOPES)
def test_no_overlapping_risk_and_reprice(scope):
    seq = frames(orders=[0, 1, 2])
    for case in CASES:
        a = operate(P, seq, {2024: "pivot"}, scope, case)
        assert a.stages == Counter(occupied=2, trades=1, idle=1)
        m = summary(a)
        assert m["gross"] == 1500 and m["net"] == sum(a.net) == a.cash - START
        assert m["net"] == 1500 - m["fee"] - m["slip"]
        assert m["overnights"] == 2 and m["exposed"] == 3 and m["trades"] == 1
        assert m["long"] == int(case != "reverse")
    main = operate(P, seq, "pivot", scope)
    assert main.net == [400, -2000, 1900, 0]
    assert summary(main)["dd"] == 2000 and summary(main)["pct"] == 0.0003
    assert operate(P, seq, "pivot", scope, "stress").net == [-200, -2000, 1300, 0]
    assert operate(P, seq, {2023: "other"}, scope).stages == Counter(cash=4)


def test_order_gate_cannot_use_an_outcome():
    seq = frames(risk=100001)
    seq[0] = seq[0]._replace(paths={})
    a = operate(P, seq, "pivot", "budget")
    assert a.stages["budget"] == 1 and a.cash == START
    seq[0] = seq[0]._replace(checks={"wave": (5000, START + 1)})
    assert operate(P, seq, "pivot", "one").stages["capital"] == 1
    assert limit(START) == 100000 and limit(START - 1) == 99999


def test_reference_and_budget_cannot_be_substituted():
    seq = frames(risk=110000)
    assert summary(operate(P, seq, "pivot", "one"))["over_cap"] == 1
    assert summary(operate(P, seq, "pivot", "budget"))["trades"] == 0
    w = price(P, run()._replace(marks=[9000], thin=1), "thin")
    assert w.penalty == 7800 and w.net == 0
    c = run()._replace(marks=[-120000], thin=1)
    assert price(P, c, "thin").net < 0


def test_month_mismatch_and_future_end_split_are_visible():
    seq = frames()
    seq[1] = seq[1]._replace(symbol="DCE.pp2409")
    with pytest.raises(ValueError, match="HELD_ACROSS_CHANGE"):
        operate(P, seq, "pivot", "one")
    with pytest.raises(ValueError, match="YEAR_END_POSITION"):
        operate(P, seq[:2], "pivot", "one")
    with pytest.raises(ValueError, match="FUTURE_IN_FIT"):
        fit(2024, [(P, seq)], False)


def test_disagreement_stays_flat_no_extra_path():
    assert agreement({"ribbon": 1, "rank": 1, "slope": 1})[1] == 0
    assert agreement({"ribbon": 1, "rank": 1, "stair": 1, "pivot": -1})[1] == 0
    assert agreement({"ribbon": 1, "rank": 1, "stair": 1, "pivot": 1}) == ("wave", 1)


def test_training_and_product_exclusion():
    row = dict(
        annual={"2021": 500, "2022": 800}, trades=12, net=1300, ex1=6, score=0.21, breach=0, margin_call=0, dd=120
    )
    cases = dict(base=row, stress=row, delay=row)
    assert training(cases, "one")["external"]
    assert training(cases, "budget")["passed"]
    assert not training({**cases, "delay": dict(row, breach=1)}, "budget")["passed"]
    assert not training({**cases, "base": dict(row, ex1=-1)}, "one")["passed"]
    scores = {p: {k: training(cases, "one") for k in POOLS[p]} for p in PRODUCTS}
    assert ranked(P, scores[P]) == POOLS[P][0]
    assert elsewhere(P, scores)[0] == CORE[0]
    scores[P] = {}
    assert elsewhere(P, scores)[0] == CORE[0]
    for p in list(PRODUCTS)[1:6]:
        for k in CORE:
            scores[p][k]["external"] = False
    assert elsewhere(P, scores)[0] is None


def test_frozen_choice_cannot_look_into_test_year():
    studies = {y: dict(target=y, through=y - 1, choices={"one": {P: dict(own=f"rule{y}")}}) for y in TARGETS}
    assert set(schedule_of(P, "one", "stage", studies).values()) == {"rule2024"}
    assert schedule_of(P, "one", "own", studies)[2025] == "rule2025"
    studies[2025]["through"] = 2025
    with pytest.raises(ValueError, match="MISALIGNED"):
        schedule_of(P, "one", "stage", studies)
