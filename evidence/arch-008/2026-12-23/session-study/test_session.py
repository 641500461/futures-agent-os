from types import SimpleNamespace
import pytest
from session_source import CLOCKS, minute, PRODUCTS, PEER, costs, grid
from session_collect import front, intervals, window, binding, guard, COUNT
from session_inputs import features, typical
from session_paths import limits, path, point
from session_rules import get_votes, DESIGNS, REFERENCES

DAY = "2024-04-12"
P = "DCE.pp"
S = "DCE.pp2409"


def bar(t, op=820000, hi=820100, lo=819900, c=820000, vol=90, oi=6000):
    return [t, 0, op, hi, lo, c, vol, oi]


def fixture():
    r = dict(
        den=140000,
        close=820000,
        prior=bar(0),
        step=100,
        low=799900,
        high=825000,
        old=0.1,
        old_v=0.2,
        d3=0.1,
        d5=0.4,
        week=0.5,
        trend=0.25,
        eff=0.15,
        rel=0.9,
        m1=0.001,
        m5=-0.01,
        month=4,
    )
    v = [bar(minute(DAY, t)) for t in range(540, 900, 5) if not (615 <= t < 630 or 690 <= t < 810)]
    return r, v


def test_data_scope():
    assert "session_rules.py" in binding()
    for i in range(len(intervals())):
        guard(i)
        w = window(i)
        market = front(w)
        for (p, s), active in market.items():
            assert (len(w.days) - min(active) + 9) * COUNT.get(p, 23) * 3 <= 10000
            for k in active:
                assert w.primary(k, p) == s or (k > w.lo and w.primary(k - 1, p) == s)
        assert all(i in market[p, w.primary(i, p)] for i in range(w.lo, w.hi) for p in PRODUCTS if w.primary(i, p))


@pytest.mark.parametrize("slot", range(3))
def test_no_later_bar_enters_any_vote_or_its_protection(slot):
    ref, bars = fixture()
    old = features(DAY, slot, ref, bars, 100)
    for row in bars:
        if row[0] >= minute(DAY, CLOCKS[slot]):
            row[2:8] = [900000, 999999, 1, 1000, 0, 0]
    assert old == features(DAY, slot, ref, bars, 100)
    for p in PRODUCTS:
        all_f = {k: old[0] for k in PRODUCTS}
        both = get_votes(p, slot, all_f)
        assert set(both) <= {1, 0, -1}
        alone = get_votes(p, slot, {p: old[0]})
        for k in range(2):
            assert (alone[k] is None) == (2 * slot + k in REFERENCES[p])
    assert all(len(DESIGNS[p]) == 6 and p != PEER[p] for p in PRODUCTS)


def test_reference_needs_three_earlier_matching_sessions():
    v = [("2024-04-10", {}), ("2024-04-11", {})]
    assert typical(v, DAY, 0) is None
    with pytest.raises(ValueError, match="ACTIVITY_LEAK"):
        typical([*v, (DAY, {})], DAY, 1)


@pytest.mark.parametrize("side", [1, -1])
def test_gaps_ambiguous_bars_and_scheduled_exit(side):
    a = side * 820000
    a0 = bar(0, hi=820800, lo=819200)
    assert point(a0, side, a - 400, a + 600, None) == (a - 400, "stop", 0, 1)
    assert point(a0, side, a - 400, a + 600, "cut") == (a, "cut", 0, 0)
    a0[2] -= side * 800
    assert point(a0, side, a - 400, a + 600, "cut") == (a - 800, "stop", 1, 0)
    assert point(bar(0, hi=820800, lo=819200), side, a - 1000, a + 800, None) is None


@pytest.mark.parametrize("side", [1, -1])
def test_same_day_costs_and_no_stale_band_fill(side):
    _, bars = fixture()
    x = SimpleNamespace(days=[DAY], primary=lambda i, p: S, final=set())
    table = {(0, P, S): bars}
    k = limits(P, DAY, (820000, 819900, 820100), side)
    assert k.distance == 4 * grid(P, DAY)
    for variant, t in enumerate([890, 890, 885, 895]):
        result = path(x, table, P, S, 0, 1, side, k, True, variant)
        assert result[:3] == [minute(DAY, 830 + 15 * (variant == 1)), minute(DAY, t), "flat"]
        assert result[-2] == [0] and result[-1] == [100, 100, 100, 100, 500, 500]
    row = next(r for r in bars if r[0] == minute(DAY, 830))
    row[2] += 200
    assert path(x, table, P, S, 0, 1, side, k, True, 0) == "band"
    row[6] = 0
    assert path(x, table, P, S, 0, 1, side, k, True, 0) == "empty"


def test_roll_pays_on_old_delivery_and_later_tick():
    x = SimpleNamespace(days=[DAY, "2024-04-15"], primary=lambda i, p: S if i == 0 else "DCE.pp2501", final=set())
    _, bars = fixture()
    k = limits(P, DAY, (820000, 819900, 820100), 1)
    night = minute(DAY, 1260)
    raw = {
        (0, P, S): bars,
        (1, P, S): [bar(night, vol=0), bar(night + 5, op=820100)],
        (1, P, "DCE.pp2501"): [bar(night, op=999999)],
    }
    result = path(x, raw, P, S, 0, 0, 1, k, False, 0)
    assert result[1:3] == [night + 5, "roll"] and result[-2] == [0, 100 * costs(P)[0].mult]
