import copy
from math import ceil
import numpy as np
import pytest
from swing_base import CASES, START
from swing_book import operate, summary
from swing_statistics import lower_bound, screening, resample, pool_pnl, display_key
from swing_timing import compare, groups, replay, mapping
from test_swing_book import frames
from test_swing_paths import P


@pytest.mark.parametrize("n,w", [(10, 10), (21, 10), (25, 6)])
def test_truncated_circular_blocks_match_scalar(n, w):
    seq = [(-1) ** i * (i + 2) for i in range(n)]
    seed = [31, 47]
    draws = 901
    result = lower_bound(seq, w, seed, 20, draws=draws)
    rng = np.random.default_rng(np.random.SeedSequence(seed))
    starts = rng.integers(n, size=(draws, n // w + 1))
    values = sorted(sum([seq[(j + k) % n] for j in row for k in range(w)][:n]) for row in starts)
    assert result["low"] == values[ceil(draws / 20) - 1]
    assert result["corrected"] == values[ceil(draws / 400) - 1]
    assert result["joint"] == values[ceil(draws / 6000) - 1]
    assert result["below"] == sum(q <= 0 for q in values)


def metrics(first=2021):
    labels = list(map(str, range(first, 2027)))
    data = dict(
        annual={y: 300 for y in labels},
        counts={y: 8 for y in labels},
        trades=len(labels) * 8,
        net=300 * len(labels),
        ex3=30,
        halves={y + s: 150 for y in labels for s in ("H1", "H2")},
        score=0.03,
        breach=0,
        margin_call=0,
        over_cap=0,
    )
    return {k: dict(copy.deepcopy(data), net=(-10 if k == "reverse" else data["net"])) for k in CASES}


def bounds():
    return [dict(width=w, low=3, corrected=2, joint=1) for w in (10, 20)]


@pytest.mark.parametrize("scope", ["budget", "one"])
def test_gates_are_nested_and_explicit(scope):
    m = metrics()
    assert screening(m, scope, "fixed", bounds())["strong"]
    b = bounds()
    b[0]["joint"] = 0
    x = screening(m, scope, "fixed", b)
    assert x["nominal"] and x["family"] and not x["strong"]
    assert not screening(m, scope, "fixed", [])["nominal"]
    m["base"]["ex3"] = 0
    assert "without_three" in screening(m, scope, "fixed", bounds())["failed"]
    m = metrics()
    m["base"]["annual"]["2026"] = -1
    assert "ending" in screening(m, scope, "fixed", bounds())["failed"]
    m = metrics()
    m["base"]["breach"] = 1
    assert screening(m, scope, "fixed", bounds())["strong"] == (scope == "one")
    m["base"]["margin_call"] = 1
    assert not screening(m, scope, "fixed", bounds())["pre"]


def test_cost_or_hold_disagreement_cannot_pass():
    for scenario in CASES:
        m = metrics(2023)
        assert screening(m, "budget", "own", bounds())["pre"]
        m[scenario]["net"] = m["base"]["net"] if scenario == "reverse" else 0
        assert not screening(m, "budget", "own", bounds())["pre"]
    assert resample(P, "one", "pivot", "fixed", [-1, 1]) == []
    with pytest.raises(ValueError, match="SCREEN_YEARS"):
        screening(metrics(2023), "one", "fixed", bounds())


def test_timing_identity_and_circular_index():
    data = frames()
    # Copy an available one-day trade so a circular shift is always feasible.
    for frame in data:
        frame.paths["w+base"] = frame.paths["w+base"]._replace(marks=[2000])
    a = operate(P, data, "pivot", "budget")
    result = compare(P, "budget", data, "pivot", summary(a), draws=20)
    assert result["tied"] == 20 and result["movable"] == 1
    blocks = groups(data, "pivot")
    lookup = mapping(P, data, "pivot")
    lookup[3, 1] = (111, 1000, 3, 700)
    assert replay("budget", blocks, lookup, [1]) == (700, 1)
    with pytest.raises(ValueError, match="CONTROL_ZERO_SHIFT"):
        compare(P, "budget", data, "pivot", dict(summary(a), net=0), draws=20)


def test_pool_tracks_only_capital_assigned_and_drawdown():
    value = pool_pnl({"2024-02-01": -1000, "2024-01-01": 500, "2023-12-29": 2 * START}, 2024, START)
    assert value["net"] == -500 and value["annual"] == {"2024": -500} and value["dd"] == 1000


def test_untraded_option_cannot_win_descriptive_ranking():
    from swing_rules import POOLS

    table = {k: dict(metrics=metrics()) for k in POOLS[P]}
    for trial in table.values():
        trial["metrics"]["base"]["trades"] = 0
    assert display_key(P, table) is None
    table["pivot"]["metrics"]["base"].update(trades=1, score=-1.0)
    assert display_key(P, table) == "pivot"
