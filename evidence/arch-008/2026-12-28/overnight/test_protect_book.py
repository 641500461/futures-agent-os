"""Simulated events for simultaneous funding, independent costs and chronology."""

from types import SimpleNamespace
import pytest

from protect_rules import PP, CU, HOG, CF, Y, DAYS
from protect_book import (
    Spec,
    SPECS,
    START,
    Panel,
    operate,
    summary,
    schedule,
    validate,
    featured,
    SCENARIOS,
    FIVE,
    PAIR,
)


def trade(p, i=0, *, side=1, risk=100000, cut=600, reserve=6000000, pnl=(4000,), missing=None):
    raw = dict(
        marks=[[n] for n in pnl],
        costs=[[50, 70, 52, 72, 500, 500, 2]],
        through=DAYS[i + len(pnl) - 1],
        reason="stop",
        thin=0,
        gap=0,
        tie=0,
        worst=min(0, *pnl),
        margin=reserve,
    )
    if missing:
        raw = missing
    return dict(
        products=[p],
        months=[p + "2107"],
        risk=risk,
        side=side,
        cut=cut,
        reserve=reserve,
        paths={c: raw for c in ("base", "plus5", "plus10", "quarter", "shorter", "longer", "delay", "reverse")},
    )


def run(events, slots=2, opposite=False, case="base", maxrisk=5000, journal=None):
    m = {p: [] for p, _, _ in SPECS[FIVE, "anchor-five"].rules}
    for day in events:
        for p in m:
            m[p].append({"A": day[p]} if p in day else {})
    s = Spec("test", "book", tuple((p, "A", 1500 if p == PP else 5000) for p in m), slots, maxrisk, opposite)
    return operate(Panel(DAYS[: len(events)], m), s, case, journal=journal), s


def test_grid_matches_plan():
    assert len(SPECS) == 53 + 6 + 30
    assert len(SCENARIOS) == 17
    assert SPECS[FIVE, featured(FIVE)].rules == (
        (PP, "S2", 1500),
        (CU, "GN", 5000),
        (HOG, "HS", 5000),
        (CF, "FC", 5000),
        (Y, "YC", 5000),
    )
    assert set(p for p, _ in SPECS) == {FIVE, PAIR, PP, CU, HOG, CF, Y}
    assert SPECS[PAIR, "anchor-two"].slots == 2
    assert SPECS[FIVE, "focus-opposite"].opposite
    assert len(SPECS[FIVE, "focus-five"].without(CU).rules) == 4


@pytest.mark.parametrize(
    "fee,op,cl", [("base", 550, 570), ("double", 1052, 1072), ("stress", 1104, 1144), ("combined", 1104, 1144)]
)
def test_overlap_and_no_same_day_funding(fee, op, cl):
    e = [
        {PP: trade(PP, pnl=(-100000, 3500, 6000)), CU: trade(CU, risk=300000, pnl=(-500, 300))},
        {HOG: trade(HOG, 1)},
        {CU: trade(CU, 2), PP: trade(PP, 2)},
        {PP: trade(PP, 3)},
    ]
    b, s = run(e, case=fee)
    assert b.net == [-100500 - 2 * op, 3800 - cl, 10000 - op - 2 * cl, 4000 - op - cl]
    assert b.flow["held"] == 2 and [t.products for t in b.orders] == [(PP,), (CU,), (CU,), (PP,)]
    assert b.orders[0].before == b.orders[1].before == START
    assert b.orders[2].before == START + sum(b.net[:2])
    assert b.orders[-1].cap < 150000
    assert b.shared["peak_slots"] == 2 and b.shared["concurrent_dates"] == 3
    assert b.shared["peak_risk"] == 400000 and b.shared["peak_margin_bound"] == 12000000
    assert b.shared["active_dates"] == 4 and b.shared["entry_cohorts"] == 3
    assert summary(b)["net"] == sum(b.net)
    b.net[0] += 1
    with pytest.raises(ValueError, match="PRIOR_EQUITY|CASH_SUM"):
        validate(b, s, fee)


@pytest.mark.parametrize("problem,expected", [("band", "band"), ("empty", "empty")])
def test_no_recycling_of_missed_attempt(problem, expected):
    event = {PP: trade(PP, cut=645), CU: trade(CU, cut=600, missing=problem, risk=210000)}
    b, _ = run([event], slots=1)
    assert not b.orders and b.flow[expected] == b.flow["competing"] == 1
    event[CU]["risk"] = 450000
    b, _ = run([event])
    assert not b.orders and b.flow["joint"] == 1


def test_cost_deduction_is_conservative_under_lower_cap():
    e = [{CU: trade(CU, pnl=(-3000,))}, {CU: trade(CU, 1, risk=500000)}]
    b, _ = run(e)
    assert len(b.orders) == 1 and b.flow["budget"] == 1
    profit, _ = run([{CU: trade(CU, pnl=(999999,))}, {CU: trade(CU, 1, risk=500001)}])
    assert len(profit.orders) == 1 and profit.flow["budget"] == 1


def test_different_constraints_have_distinct_rejections():
    e = [{PP: trade(PP), CU: trade(CU, risk=400001)}]
    assert run(e)[0].flow["joint"] == 1
    assert run(e, maxrisk=10000)[0].flow["trades"] == 2
    e[0][CU]["risk"] = 300000
    assert run(e, opposite=True)[0].flow["direction"] == 1
    e[0][CU]["side"] = -1
    assert run(e, opposite=True)[0].flow["trades"] == 2
    e[0][CU]["reserve"] = START
    assert run(e)[0].flow["capital"] == 1


def test_cohort_gap_losses_not_netted():
    e = [{PP: trade(PP, risk=140000, pnl=(-150000,)), CU: trade(CU, risk=360000, pnl=(-380000,))}]
    b, _ = run(e)
    assert b.shared["peak_risk"] == 500000 and b.shared["cohort_over"] == 1
    assert summary(b)["breach"] == 1
    e[0][PP] = trade(PP, pnl=(500000,))
    e[0][CU] = trade(CU, risk=360000, pnl=(-510000,))
    assert run(e)[0].shared["cohort_over"] == 1


def test_inaccessible_paths_only_cut_risk_and_symbol_affect_arbitration():
    b = SimpleNamespace(cash=START)
    s = SPECS[FIVE, "focus-two"]
    proposals = [
        (p, "K", 5000, dict(risk=100000, cut=cut, reserve=200000), 1) for p, cut in ((Y, 600), (PP, 645), (CF, 600))
    ]
    out = schedule(b, s, proposals, [])
    assert [q[0] for q in out] == [CF, Y, PP]
    assert out[-1][-2] == "competing"
    assert out == schedule(b, s, proposals[::-1], [])


def test_repricing_validates_and_missing_exit_blocks():
    with pytest.raises(ValueError, match="UNRESOLVED_POSITION"):
        run([{CU: trade(CU, missing="unresolved")}])
    b, s = run([{PP: trade(PP)}])
    b.orders[0].priced.pnl[0] += 1
    with pytest.raises(ValueError, match="REPRICED"):
        validate(b, s, "base")


def test_target_through_uses_only_alternate_target_event():
    p = trade(PP)
    p["paths"]["through"] = "empty"
    b, _ = run([{PP: p, CU: trade(CU)}], case="through_stress")
    assert b.flow["empty"] == 1 and b.net == [4000 - 1104 - 1144]
