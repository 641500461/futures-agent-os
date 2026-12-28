"""Diagnostic-only fixtures. Real performance is evaluated exclusively with verified history."""

from types import SimpleNamespace

import pytest

from rotation_rules import (
    AFTER,
    AM,
    CU,
    HOG,
    PP,
    DAYS,
    PRODUCTS,
    TIERS,
    PLAN,
    RULES,
    PRIMARY,
    confirmation,
    decide,
    efficient,
    entry,
    fixed,
    market,
    symbols,
    week_start,
)
from rotation_paths import replay
from rotation_source import CELLS, create, unpack, validate
from spread_signals import Market, terms


def features(**options):
    d = dict(
        am=1,
        net=1,
        move20=1,
        week=1,
        strong=True,
        level=1,
        swing=1,
        first=True,
        breakout=1,
        narrow=True,
        pre="2107",
        post="16001",
        failed=0,
        curve=dict(level=1, pos=4, neg=1, slope5=0, slope20=-1),
        positive=[1],
    )
    return d | options


def test_locked_universe():
    assert len(PRODUCTS) == 10 and set(PRIMARY) == {CU, HOG, PP}
    assert TIERS[CU] == 5000 and len(fixed(CU)) == 10
    assert sum(len(fixed(p)) for p in PRODUCTS) == PLAN["inference"]["fixed"] == 93
    assert all(set(decide(p, features())) <= set(RULES[p]) for p in PRODUCTS)
    assert all(1 <= m[1] <= 20 for p in PRODUCTS for m in RULES[p].values())


@pytest.mark.parametrize(
    "cut,start,delayed",
    [(600, 630, 645), (615, 630, 645), (645, 660, 675), (660, 675, 810), (675, 810, 825), (690, 810, 825)],
)
def test_clock(cut, start, delayed):
    assert (entry(cut), entry(cut, 1)) == (start, delayed)
    assert start >= cut + 15


def test_no_self_retest_or_mutation():
    assert confirmation("7666", AM, False)[0] is None
    assert confirmation("2766", AM, False)[0] == 570
    assert confirmation("2166", AM, False)[0] == 585
    assert confirmation("7!---", AFTER, True)[0] == 615
    assert confirmation("1!777", AFTER, True) == (None, "invalid")
    assert confirmation("1-777", AFTER, True) == (None, "missing")
    assert confirmation("62626", AFTER, True) == (None, "untouched")
    assert confirmation("10020", AFTER, True) == (None, "unrecovered")
    assert confirmation("!267", AM, False)[0] == 600


def test_touch_mirror_and_tolerance():
    rows = [
        [0, 0, 101, 106, 101, 105, 10, 9],
        [1, 0, 105, 105, 90, 99, 11, 7],
        [2, 0, 99, 107, 96, 98, 3, 3],
        [3, 0, 101, 106, 101, 105, 0, 0],
    ]
    mirror = [[t, n, 200 - op, 200 - lo, 200 - hi, 200 - cl, v, oi] for t, n, op, hi, lo, cl, v, oi in rows]
    assert symbols(rows, 100, 1, 1) == symbols(mirror, 100, -1, 1) == "71!-"
    assert symbols(rows, 100, 1, 0) == "6!!-"


def test_confirm_alternatives_only_use_admissible_prefixes():
    v = decide(CU, features())
    assert v["B1"] == v["B2"] == (1, 645, 8)
    assert v["C1"] == v["C2"] == v["C3"] == (1, 600, 8)
    assert decide(CU, features(post="16-!!")) == v
    later = decide(CU, features(pre="6666"))
    assert later["C2"] == v["B2"] and "C1" not in later
    assert set(decide(CU, features(narrow=False))) == set(v) - {"B0", "B1", "C3"}
    assert "B2" not in decide(CU, features(breakout=0))


def test_switches_and_threshold():
    assert not efficient([500] * 21)
    assert efficient([100] + [101] * 18 + [113, 106])  # six net over twenty absolute
    assert not efficient([100] + [101] * 18 + [114, 106])
    strong = decide(HOG, features())
    assert strong["T0"] == strong["T1"] == strong["H0"]
    assert "H1" not in strong
    weak = decide(HOG, features(level=0, strong=False, swing=-1, week=-1, failed=1))
    assert weak["T1"] == weak["H1"] == weak["H2"] == weak["H3"]
    assert "T0" not in weak and "H0" not in weak
    assert "T1" not in decide(HOG, features(net=0, strong=False, swing=0))


def test_curve_is_conditional_on_prior_observations():
    v = decide(PP, features())
    assert v["P0"] == (1, 600, 12)
    assert v["P1"] == v["P2"] == v["P3"] == v["L0"] == (1, 600, 20)
    assert {"P5", "P4"}.isdisjoint(v)
    other = decide(PP, features(first=False, curve=dict(level=1, pos=3, neg=1, slope5=1, slope20=1)))
    assert "P4" in other and "P5" in other and {"L0", "P2", "P3"}.isdisjoint(other)
    assert not any(k.startswith("P") for k in decide(PP, features(curve=None)))
    short = decide(PP, features(am=-1, week=-1, move20=-1, curve=dict(level=-1, pos=1, neg=4, slope5=0, slope20=-1)))
    assert short["P2"] == short["P5"] == (-1, 600, 20)
    assert week_start("2026-05-06", "2026-04-30")
    assert not week_start("2026-05-07", "2026-05-06")


def test_data_shape():
    assert len(CELLS) == 48
    for p in PRODUCTS:
        intervals = [(a, b) for a, b, _, _, group in CELLS if p in group]
        assert [i for a, b in intervals for i in range(a, b)] == list(range(len(DAYS)))
    for n, (a, b, end, last, group) in enumerate(CELLS):
        x = create(n)
        assert end == min(b + 25, last + 1) and (end - a + 4) * 111 <= 10000
        assert {s for s, _ in x.keys()} == set(group)
        assert all(
            s == x.primary(i, p) or (p == PP and s == x.codes(i, p)[1]) or s == x.primary(i - 1, p)
            for (p, s), indices in x.keys().items()
            for i in indices
        )
    with pytest.raises(ValueError, match="PART_BOUNDS"):
        validate(0, {"index": 1})
    with pytest.raises(ValueError, match="MENU"):
        unpack(PP, dict(facts=features(), events=[]))


def setup(px=7000000):
    days = ("2025-01-06", "2025-01-07")
    day = market.minute(days[0])
    first = day + 630
    symbol = "SHFE.cu2502"
    x = SimpleNamespace(days=days, primary=lambda i, p: symbol, final=set(), bars={})
    a = Market(CU, symbol, 1000, (px,) * 61, 140000, ((day + 585, 0, px, px, px, px, 10, 7),), 100, 5)
    k = terms(a, None, 1)
    b = [first, 0, px, px + 2000, px - 2000, px, 55, 9]
    return x, {(0, CU, symbol): {first: b}}, k, b


def test_open_band_and_physical_roll():
    x, t, k, b = setup()
    assert replay(x, t, 0, k, 1, 645) == "empty"
    assert replay(x, t, 0, k._replace(refs=(b[2] + k.bands[0] + 1000,)), 1, 630) == "band"
    x.primary = lambda i, p: k.symbols[0] if i == 0 else "SHFE.cu2503"
    stamp = market.minute(x.days[0], 1260)
    t[1, CU, k.symbols[0]] = {stamp: [stamp, 0, b[2] + 1000, b[2] + 1000, b[2] + 1000, b[2] + 1000, 20, 8]}
    z = replay(x, t, 0, k, 1, 630, trace=True)
    assert z["reason"] == "roll" and z["marks"] == [[0], [5000]]
    assert z["through"] == x.days[1] and z["trace"][-1][-1] == stamp


def test_stop_gap_before_clock_and_no_cherry_picking():
    x, t, k, b = setup()
    b[4] = b[2] - k.distance
    z = replay(x, t, 0, k, 1, 630, trace=True)
    assert z["reason"] == "stop" and z["start"] == z["end"] and z["gap"] == 0
    b[4] = b[2] - 1000
    stamp = market.minute(x.days[0], 1260)
    hit = b[2] - k.distance - 1000
    t[1, CU, k.symbols[0]] = {stamp: [stamp, 0, hit, hit + 2000, hit - 1000, hit, 20, 8]}
    z = replay(x, t, 0, k, 1, 630, trace=True)
    assert z["reason"] == "stop" and z["gap"] == 1 and z["marks"] == [[0], [-(k.distance + 1000) * 5]]
