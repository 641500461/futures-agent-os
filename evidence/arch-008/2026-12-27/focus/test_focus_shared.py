import pytest

from focus_rules import HOG, PP, CU, DAYS, source
from focus_shared import OFFSET, decide, simulate


def test_first_fundable_opportunity_observes_cash_before_this_trade():
    # 1,500 at 0.15% fails if even one fen has been lost.
    a = (PP, "F3", 150000, 100000, 1500)
    b = (HOG, "H1", 350100, 400000, 10000)
    c = (CU, "C1", 400000, source.START + 1, 5000)
    assert decide([c, a, b], source.START) == (PP, "F3", 150000)
    assert decide([c, a, b], source.START - 1) == (HOG, "H1", 999999)
    assert decide([c], source.START) is None


def test_an_unfillable_first_open_cannot_be_replaced_retroactively():
    rows = [{} for _ in DAYS[OFFSET:]]
    rows[0] = {
        PP: ((PP, "F3", 120000, 300000, 1500), dict(paths={"base": "band"})),
        CU: ((CU, "C1", 400000, 800000, 5000), dict(paths={"base": "empty"})),
    }
    for order, k in (((PP, CU), "band"), ((CU, PP), "empty")):
        b, conflicts = simulate(rows, order, "base")
        assert conflicts == 1 and b.stages[k] == 1 and b.stages["idle"] == len(rows) - 1
        assert b.cash == source.START and not b.orders
    with pytest.raises(ValueError, match="POOL"):
        simulate(rows, (CU, CU), "base")


def test_close_blocks_new_signals_in_other_markets_through_the_whole_session():
    days = DAYS[OFFSET:]
    rows = [{} for _ in days]
    leg = dict(
        start=112,
        end=1111,
        reason="time",
        through=days[1],
        gap=0,
        thin=0,
        tie=0,
        worst=-200,
        margin=200000,
        costs=[[100, 100, 100, 100, 500, 500, 2]],
        marks=[[200], [-100]],
    )
    rows[0] = {
        PP: (
            (PP, "F3", 120000, 300000, 1500),
            dict(side=1, risk=120000, reserve=300000, months=["DCE.pp2305"], paths={"base": leg}),
        )
    }
    rows[1] = rows[2] = {CU: ((CU, "C1", 400000, 800000, 5000), dict(paths={"base": "empty"}))}
    b, n = simulate(rows, (PP, CU), "stress")
    assert b.net[:3] == [-1000, -1300, 0] and b.cash == source.START - 2300
    assert b.stages["empty"] == b.stages["occupied"] == 1 and n == 0
