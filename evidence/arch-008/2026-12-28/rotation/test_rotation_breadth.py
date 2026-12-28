"""Funding, opportunity cost, linked replacement and multiple comparison tests."""

from copy import deepcopy

import pytest
from rotation_breadth import POOLS, GROUP, compete, select, independent, replacement
from rotation_rules import CU, PP, PRODUCTS, DAYS, HOG, market, META
from rotation_eval import accounts, classify, difference
from spread_account import Panel
from spread_signals import CASES


def sample(p, delta, risk=100000, cut=600, count=1):
    t = market.minute(DAYS[0], 630)
    body = dict(
        reason="time",
        start=t,
        end=t + 10,
        through=DAYS[count - 1],
        marks=[[0]] * (count - 1) + [[delta]],
        gap=0,
        worst=min(delta, 0),
        margin=10000,
        thin=0,
        tie=0,
        costs=[[100, 100, 100, 100, 100, 100, 2]],
    )
    return dict(
        products=[p],
        months=[p + "2501"],
        side=1,
        risk=risk,
        reserve=1000000,
        cut=cut,
        paths=dict(base=body, delay="band"),
    )


def table(seq):
    return Panel(DAYS[: len(seq)], {"T0": seq})


def shared(cu, pp, mode="small", case="base", members=(CU, PP)):
    return compete({CU: table(cu), PP: table(pp)}, members, "T0", mode, case)


def test_pool_and_family():
    assert POOLS == 36 and sum(len(accounts(p)) for p in PRODUCTS) == META["accounts"] == 113
    assert set(GROUP["all"]) == set(GROUP["focus"]) | set(GROUP["other"])
    assert set(GROUP["focus"]).isdisjoint(GROUP["other"])


def test_cut_before_size_and_lexicographic_tie():
    assert select([(CU, 600, 350000, 0), (PP, 615, 150000, 0)], 100000000, "small") == (CU, 1)
    assert select([(CU, 600, 350000, 0), (PP, 600, 150000, 0)], 100000000, "small") == (PP, 2)
    assert select([(PP, 600, 150000, 0), (CU, 600, 350000, 0)], 100000000, "large") == (CU, 2)
    assert select([(CU, 600, 350000, 0), (PP, 600, 350000, 0)], 100000000, "large") == (PP, 2)
    assert select([(CU, 600, 499999, 0), (PP, 600, 100000, 120000000)], 99000000, "small") == (None, 0)


def test_no_second_chance():
    missed = sample(CU, 12000, risk=80000)
    missed["paths"]["base"] = "band"
    winner = sample(PP, 21000)
    pool, _ = shared([missed], [winner])
    assert pool.cash == 100000000 and pool.stages["band"] == 1
    pool, _ = shared([missed], [winner], "large")
    assert pool.metric["net"] == 20600
    pool, _ = shared([missed], [winner], "large", "combined")
    assert pool.metric["net"] == 0


def test_post_as_you_go_includes_exit_date():
    a = sample(CU, 10000, count=2)
    a["paths"]["base"]["marks"] = [[-5000], [15000]]
    b = sample(PP, 7000)
    x, _ = shared([a, None], [None, b])
    assert x.net == [-5200, 14800] and x.stages["occupied"] == 1
    assert x.metric["dd"] == 5200 and len(x.orders) == 1


def test_displacement_and_annual_totals():
    cu = sample(CU, 4000)
    pp = sample(PP, -1000, 150000)
    a, _ = shared([cu], [pp], members=(PP,))
    b, _ = shared([cu], [pp])
    c = independent({PP: a, CU: b}, (PP, CU))[0]
    assert c["net"] == 2200 and c["positive"] == 1 and c["ex_product"] == -1400
    out = replacement(a, b)
    assert out["displaced"] == -1400 and out["subsequent_focus"] == 3600 and out["delta"] == 5000
    with pytest.raises(ValueError, match="MISMATCHED_DELIVERY"):
        difference(a, b)


def test_paired_timing_and_opportunity_cost():
    a = sample(CU, 4000)
    b = sample(CU, 6000)
    b["paths"]["base"]["start"] += 5
    x, _ = shared([a], [None])
    y, _ = shared([b], [None])
    match, v = difference(x, y)
    assert v == [2000] and match["counts"]["retimed"] == 1 and match["ex3"] == 0
    same, _ = difference(x, x)
    assert same["counts"]["same"] == 1 and not same["effects"]
    empty, _ = shared([None], [None])
    assert difference(x, empty)[0]["counts"]["lost_net"] == -3600


def test_screen_requires_both_costs_and_concentration():
    m = dict(
        annual={str(y): 100000 for y in range(2021, 2027)},
        halves={str(h): 10 for h in range(9)},
        counts={str(y): 10 for y in range(2021, 2027)},
        net=600000,
        trades=60,
        ex3=510000,
        after_year=500000,
        after_both=400000,
        over_cap=0,
        breach=0,
        margin_call=0,
        incomplete=False,
    )
    row = dict(metrics={c: deepcopy(m) for c in CASES})
    row["metrics"]["reverse"]["net"] = -2000
    blocks = [dict(width=w, low=5, corrected=2, joint=1) for w in (10, 20, 40)]
    assert classify(row, blocks)["full"]
    assert not classify(row, [])["full"]
    row["metrics"]["stress"]["after_both"] = 0
    gate = classify(row, blocks)
    assert not gate["full"] and gate["prior_economic"] and not gate["both"]


def test_no_duplicate_markets():
    with pytest.raises(ValueError, match="ORDER_DATES"):
        compete({HOG: table([None])}, (HOG, HOG), "T0", "small", "base")
