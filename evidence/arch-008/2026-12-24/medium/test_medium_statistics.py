"""Require fixed date blocks, screen all primary cases and account for opportunity costs."""

import numpy as np
import pytest
from medium_source import CASES
from medium_statistics import synchronized, gate, compare


def test_circular_blocks_include_idle_days_and_truncated_end():
    paths = {"a": [3, 1, 0, 0, 0, -4, 2], "b": [6, 2, 0, 0, 0, -8, 4], "c": [1] * 7}
    got = synchronized(paths, 3, draws=20000)
    for k in ("low", "corrected", "joint"):
        assert got["a"][k] * 2 == got["b"][k]
        assert got["c"][k] == 7
    rng = np.random.default_rng([20261224, 73, 3])
    starts = rng.integers(7, size=(20000, 3))
    x = paths["a"]
    recovered = sorted(sum(x[(u + j) % 7] for u in (s, t) for j in range(3)) + x[v] for s, t, v in starts)
    assert got["a"]["joint"] == recovered[0] and got["a"]["low"] == recovered[999]
    with pytest.raises(ValueError):
        synchronized({"a": [0, 0], "b": [0]}, 1, draws=20000)


def test_economic_checks_independent_of_statistics_and_quarter_sensitivity():
    a = dict(
        trades=36,
        annual={str(y): 100 for y in range(2021, 2027)},
        counts={str(y): 6 for y in range(2021, 2027)},
        halves={str(i): 50 for i in range(12)},
        ex3=350,
        net=600,
        over_cap=0,
        margin_call=0,
        breach=0,
    )
    m = {k: dict(a) for k in CASES}
    m["reverse"]["net"] = -100
    bounds = [dict(width=w, low=30, corrected=20, joint=5) for w in (10, 20, 40)]
    assert gate(m, bounds)["strong"]
    assert not gate(m, bounds[:-1])["strong"]
    bounds[-1]["joint"] = -1
    assert gate(m, bounds)["economic"] and not gate(m, bounds)["strong"]
    m["stress"]["ex3"] = -1
    assert not gate(m, bounds)["economic"]
    m["stress"]["ex3"] = 1
    m["quarter"]["net"] = -1
    assert not gate(m, bounds)["economic"]


def test_turnover_requires_distinct_net_and_pre_cost_effects():
    a = dict(net=50, fee=10, slip=40, gross=100, trades=5)
    b = dict(net=75, fee=5, slip=10, gross=90, trades=1)
    assert compare(b, a) == dict(gross=-10, cost_saved=35, net=25, trades=-4)
    with pytest.raises(ValueError):
        compare(dict(b, net=76), a)
