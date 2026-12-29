"""Hand-checked decision and cash arithmetic, independent of provider access."""

from types import SimpleNamespace
from dataclasses import replace
import pytest
import solo_rules as r
from solo_paths import market, setup, trajectory, price
from spread_signals import Market


def candle(i, minute, op, close=None, oi=500):
    end = op if close is None else close
    return [market.minute(r.DAYS[i], minute), 0, op, max(op, end), min(op, end), end, 100, oi]


def simple(p=r.CF):
    a = 1_550_000
    h = [candle(i, 0, a - 5000, a) for i in range(61)]
    am = tuple(candle(61, n, a, a + 500) for n in r.DAY_TIMES[:4])
    near = Market(p, "CZCE.CF109", 500, (a,) * 61, 14 * 5000, am, 500, 5)
    prev = [candle(60, n, a) for n in r.DAY_TIMES[:4]]
    return near, h, prev


def test_only_completed_prefix():
    a, h, prev = simple()
    z = r.features(a, None, h, 1, prev, [], a.am)
    assert not z["volume"] and not z["night"] and "after" not in z
    assert not r.vote(r.CF, "A", z)
    with pytest.raises(ValueError, match="CUTOFF"):
        r.features(a, None, h, 1, prev, [], a.am + (candle(61, 600, 1550000),))
    with pytest.raises(ValueError, match="CUTOFF"):
        r.features(a, None, h, 1, prev, [a.am[0]], a.am)
    extra = tuple(candle(61, n, 1_550_000) for n in r.DAY_TIMES[4:])
    late = r.features(a, None, h, 1, prev, [], a.am + extra)
    assert "after" in late and "fail5" not in late


def test_near_far_only_before_am_close():
    a, h, prev = simple(r.PP)
    far = replace(a, closes=a.closes[-21:])
    z = r.features(a, far, h, 1, prev, [], a.am)
    assert z["tail"] == z["relief"] == z["slope"] == 0
    assert not r.vote(r.PP, "A", z)
    with pytest.raises(ValueError, match="PP_LATER"):
        r.features(a, replace(far, am=far.am[1:]), h, 1, prev, [], a.am)


def test_integer_budget():
    a, *_ = simple()
    k, fee = setup(replace(a, tr14=14 * 20100), 1, r.EXITS["trend"])
    assert k.distance == 16500 and k.bands == (5500,) and fee == 11720
    assert k.risk == 16500 * 5 + 11720
    assert setup(a, -1, r.EXITS["day"])[0].distance == 2000


@pytest.mark.parametrize("side", [1, -1])
def test_night_not_first_bar(side):
    a, *_ = simple()
    spec = r.EXITS["night"]
    k, f = setup(a, side, spec)
    i = 61
    op = k.refs[0]
    x = SimpleNamespace(days=r.DAYS, primary=lambda j, p: a.symbol, final=set())
    first = {(i, a.p, a.symbol): {t: candle(i, t, op) for t in (870, 875, 880, 885, 890, 895)}}
    other = {0: candle(i, 1260, op)}
    other.update({t: candle(i + 1, t, op) for t in (540, 585, 600, 630)})
    first[i + 1, a.p, a.symbol] = other

    def path():
        return trajectory(x, first, i, k, "overnight", 1, 870, close_at=600, trace=True)

    assert path()["end"] == other[600][0] and path()["reason"] == "time"
    other[0] = candle(i, 1260, op - side * (k.distance + 500))
    u = path()
    assert u["end"] == other[0][0] and u["reason"] == "stop" and u["gap"]
    assert sum(d[0] for d in u["marks"]) == -(k.distance + 500) * a.mult
    x.primary = lambda j, p: a.symbol if j == i else "new"
    other[0] = candle(i, 1260, op)
    assert path()["reason"] == "roll" and path()["end"] == other[0][0]


def test_day_exit_and_delays():
    a, *_ = simple()
    k, f = setup(a, 1, r.EXITS["day"])
    i = 61
    op = k.refs[0]
    array = [candle(i, t, op) for t in (*range(630, 690, 5), *range(810, 900, 5))]
    key = (i, a.p, a.symbol)
    x = SimpleNamespace(days=r.DAYS, primary=lambda j, p: a.symbol, final=set(), bars={key: array[::3]})
    paths = price(x, {key: dict(enumerate(array))}, i, k, 0, 630, "day")
    for name, u in paths.items():
        assert u["start"] == market.minute(r.DAYS[i], 630 + {"delay": 15, "plus5": 5, "plus10": 10}.get(name, 0))
        assert u["end"] == market.minute(r.DAYS[i], {"shorter": 870, "longer": 890}.get(name, 885))
        assert len(u["marks"]) == 1 and u["reason"] == "day"
