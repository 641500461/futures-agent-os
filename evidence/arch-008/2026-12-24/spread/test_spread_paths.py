"""Small deterministic fixtures. No market access."""

from types import SimpleNamespace
from dataclasses import replace
import pytest

from spread_source import DAYS, PRODUCTS, START, TIERS, budget, market
from spread_signals import Market, terms, profile, PEERS, regression, width_rank, observed, squeeze, candidates
from spread_paths import traded

p, peer = "DCE.pp", "SHFE.fu"


def sample_market(product=p):
    scale = market.costs(product)[0].mult
    return Market(
        product,
        product + "2105",
        100,
        (700000,) * 61,
        140000,
        tuple([market.minute(DAYS[1], u), 0, 700000, 701000, 699000, 700000, 20, 100] for u in (540, 555, 570, 585)),
        100,
        scale,
    )


def mock():
    days = DAYS[1:5]
    a, b = sample_market(p), sample_market(peer)
    return SimpleNamespace(days=days, final={3}, primary=lambda i, q: q + "2105"), a, b


def add(x, tape, a, j, u, change=0, lo=0, hi=0, cl=None):
    stamp = market.minute(x.days[j], u)
    px = 700000 + change
    tape.setdefault((j, a.p, a.symbol), {})[stamp] = [
        stamp,
        0,
        px,
        px + hi,
        px - lo,
        px if cl is None else px + cl,
        10,
        100,
    ]
    return stamp


def test_tier_and_terms():
    assert tuple(budget(t, START) for t in TIERS) == (100000, 150000, 200000, 300000, 500000, 1000000)
    assert budget(1500, START + 2000000) == 150000 and budget(1500, START // 2) == 75000 and budget(1000, -1) == 0
    with pytest.raises(ValueError):
        budget(2500, START)
    x, a, b = mock()
    solo = terms(a, None, 1)
    pair = terms(a, b, 1)
    assert (solo.distance, solo.bands) == (8000, (2500,))
    assert pair.distance == 6000 and pair.bands == (2500, 2500) and pair.reserve > solo.reserve
    assert pair.risk > pair.distance + 6000 and pair.risk == terms(a, b, -1).risk
    assert terms(a, replace(b, closes=(*b.closes[:-1], b.closes[-1] + 5000)), 1).distance == 11181


def test_no_future_observations():
    i = 70
    s = sample_market()
    hist = [[market.minute(d), 0, 0, 700100, 699900, 700000, 1, 1] for d in DAYS[i - 21 : i]]
    am = [[market.minute(DAYS[i], u), 0, 0, 700100, 699900, 700000, 1, 1] for u in (540, 555, 570, 585)]
    x = SimpleNamespace(days=DAYS)
    assert observed(x, i, p, s.symbol, hist, am).tr14 == 2800
    with pytest.raises(ValueError, match="SIGNAL_CUTOFF"):
        observed(x, i, p, s.symbol, hist, [*am, [market.minute(DAYS[i], 600)]])
    hist[-1][0] = market.minute(DAYS[i])
    with pytest.raises(ValueError, match="SAME_DELIVERY"):
        observed(x, i, p, s.symbol, hist, am)


def test_decision_conditions():
    assert width_rank([100] * 59) == 40
    assert regression([0] * 20, [0] * 20) == (0, 0, 0)
    assert regression(list(range(0, 40, 2)), list(range(20))) == pytest.approx((2, 1, 0))
    z = dict(
        am=0.16,
        escape=1,
        q=0.001,
        fire=1,
        quiet=True,
        volume=True,
        nr=True,
        bw=12,
        bb=1,
        place=0.4,
        rel=0.85,
        m1=1,
        m5=1,
        night=1,
        month=10,
        turn=1.3,
        late=1,
        weekly=1,
        build=1,
        jump=1,
        oi=1,
        week=1,
    )
    assert all(profile(PEERS[product][3], z, 1) for product in PRODUCTS)
    assert squeeze(p, z) == dict.fromkeys(("Q1", "Q2", "Q3", "Q4"), 1)
    assert squeeze(p, {**z, "m1": -1, "m5": -1})["Q3"] == 0
    assert squeeze(p, {**z, "night": -1})["Q4"] == 0
    assert candidates(p, {p: "warm"}) == ({}, {})
    assert set(candidates(p, {p: (sample_market(), None, z), peer: "warm"})[0]) == set(squeeze(p, z))


def test_spread_trigger_next_common_quarter_and_impact():
    x, a, b = mock()
    f = {}
    k = terms(a, b, 1)
    for u in (630, 635, 640):
        add(x, f, a, 0, u, cl=-2000)
        add(x, f, b, 0, u, lo=200)
    add(x, f, a, 0, 645, change=-10000)
    finish = add(x, f, a, 0, 650, change=-2100)
    add(x, f, b, 0, 650, hi=300)
    leg = traded(x, f, 0, k, 1, 0, True)
    assert leg["reason"] == "spread" and leg["gap"] == 1 and leg["end"] == finish
    assert leg["impact"][:2] == [2000, 3000] and leg["marks"] == [[-10500, 0]]
    assert len(leg["trace"]) == 1 and leg["trace"][0][-1] == finish
    assert traded(x, f, 0, k, 1, 1, True) == "empty"


def test_recovery_in_same_quarter_and_actual_roll():
    x, a, b = mock()
    f = {}
    for u, change in ((630, -1800), (640, 0), (645, -100)):
        add(x, f, a, 0, u, cl=change)
        add(x, f, b, 0, u)
    k = terms(a, b, 1)
    assert traded(x, f, 0, k, 2, 0, False) == "unresolved"
    x.primary = lambda i, q: q + ("2109" if i == 1 and q == peer else "2105")
    for leg in (a, b):
        add(x, f, leg, 1, 540, change=100)
    r = traded(x, f, 0, k, 2, 0, False)
    assert r["reason"] == "roll" and r["marks"] == [[-500, 0], [1000, -1000]]


@pytest.mark.parametrize("side", [-1, 1])
def test_solo_stop_and_gap(side):
    x, a, _ = mock()
    k = terms(a, None, side)
    f = {}
    add(x, f, a, 0, 630, hi=9000, lo=9000)
    r = traded(x, f, 0, k, 2, 0, True)
    assert r["reason"] == "stop" and r["marks"] == [[-40000]] and not r["gap"]
    add(x, f, a, 0, 630)
    add(x, f, a, 1, 540, change=-side * 9000)
    r = traded(x, f, 0, k, 2, 0, True)
    assert r["gap"] and r["marks"] == [[0], [-45000]]
    add(x, f, a, 0, 630, change=2600)
    assert traded(x, f, 0, k, 2, 0, False) == "band"
