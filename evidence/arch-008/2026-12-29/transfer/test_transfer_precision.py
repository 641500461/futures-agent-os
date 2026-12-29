"""Compare each secondary precision calculation with exhaustive, independent small samples."""

from itertools import product
from math import isclose
import numpy as np
import pytest
from transfer_rules import read, BOTH, STARTS, PARENTS, with_copper, TARGET, BENCH
from transfer_precision import spans, interval, sparse_interval, estimate, OUTPUT, overall, status, finest
from transfer_eval import RESULT


def enumerate_paths(values, width):
    n = len(values)
    pieces = [width] * (n // width)
    if n % width:
        pieces.append(n % width)
    totals = []
    for points in product(range(n), repeat=len(pieces)):
        totals.append(sum(values[(i + j) % n] for i, m in zip(points, pieces, strict=True) for j in range(m)))
    return sum(v <= 0 for v in totals) / len(totals)


@pytest.mark.parametrize(
    "net", ((2, -1, 1, -1), (-3, 2, -1, 2, 0), (801, -400, -200, 750), (-3, -2, -2, -1), (0, 0, 0, 0), (2, 3, 3, 2))
)
@pytest.mark.parametrize("length", (1, 2, 3, 4))
def test_precision_discrete_laws(net, length):
    p = enumerate_paths(net, length)
    terms = spans(net, length)
    assert len(terms[1]) == len(terms[2]) == len(net)
    for step in (1, 2, 3, 10, 500, finest(terms)):
        z = interval(terms, step)
        assert z["low"] <= p <= z["high"]
        if step == 1:
            assert isclose(z["high"], p, abs_tol=2e-9) and z["maximum_error"] == 0
    r = sparse_interval(terms)
    if r:
        assert r["low"] <= p <= r["high"] and r["high"] - r["low"] < 3e-9
    else:
        assert p == 0
    b = estimate(net, length, 800)
    assert b["low"] <= p <= b["high"]


def test_threshold_ties_stay_unknown():
    assert status({"low": 0.05 / 800, "high": 0.05 / 800}, 800) == "unclear"
    assert overall(["below", "unclear"]) == "unclear"
    assert overall(["unclear", "above"]) == "above"


def test_shorter_last_block_distribution():
    r, b, t = spans([2, 3, 7, 11, 13], 2)
    assert r == 2 and np.array_equal(t, [2, 3, 7, 11, 13]) and np.array_equal(b, [5, 10, 18, 24, 15])
    assert np.all(spans([2, 3, 7, 11, 13], 5)[2] == 0)


def test_boundaries_and_secondary_results_are_not_silently_substituted():
    results = read(RESULT)["accounts"]
    d = read(OUTPUT)
    accounts = d.keys() & results.keys()
    assert len(accounts) == 65
    assert {n for n, g in results.items() if g["gate"]["cost_and_tail"]} <= accounts
    assert sum(r["gate"]["stress_family"] for r in results.values()) == 4
    assert [n for n in accounts if d[n]["2021"]["stress"]["family"] == "below"] == [with_copper(TARGET, "CDN")]
    assert all(d[n]["2023"]["stress"]["family"] == "above" for n in accounts)
    assert all(d[n][str(y)][c]["wide"] == "above" for n in d for y in STARTS for c in BOTH)
    assert all(d[n][str(y)][c]["family"] != "unclear" for n in d for y in STARTS for c in BOTH)
    assert d.keys() - accounts == {with_copper(n, "CA") + ">" + with_copper(n, "CDn") for n in PARENTS}
    assert all(d[n]["2023"]["stress"]["family"] == "below" for n in d.keys() - accounts)
    assert all(d[n]["2021"]["stress"]["family"] == "above" for n in (BENCH, TARGET))
