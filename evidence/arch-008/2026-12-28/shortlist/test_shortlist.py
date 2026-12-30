"""Toy accounts cover score and calendar boundaries independently of the archive."""

from copy import deepcopy
from fractions import Fraction as F

import pytest

from shortlist import COMMON, N, PRODUCTS, YEARS, Ranking, archived, average, coverage, grade, grid_from, rank
from shortlist_history import masks, sample


def example():
    m = dict(
        annual={y: 500 for y in YEARS},
        counts={y: 5 for y in YEARS},
        net=3000,
        trades=30,
        dd=1500,
        ex3=1,
        breach=0,
        over_cap=0,
        margin_call=0,
        incomplete=False,
    )
    return {k: deepcopy(m) for k in ("base", "stress", "combined", "delay")}


def test_seven_points_and_no_gate():
    table = example()
    assert grade(table).value == 100
    t = table["stress"]
    t["annual"][2021] -= 3000
    t["net"] = 0
    assert grade(table).points == 0
    assert grade(table, mode="base").value == 100


@pytest.mark.parametrize(
    "key,case,index", [("ex3", "stress", 3), ("breach", "base", 6), ("dd", "base", 4), ("net", "combined", 5)]
)
def test_one_check_fails(key, case, index):
    m = example()
    m[case][key] = {"ex3": 0, "breach": 1, "dd": 3000, "net": 0}[key]
    if key == "net":
        m[case]["annual"] = {y: 0 for y in YEARS}
    g = grade(m)
    assert g.value == F(600, 7) and not g.tests[index]
    assert (grade(m, mode="no_overrun").value == 0) == (key == "breach")


def test_same_year_and_latest_pair():
    m = example()
    for c, bad in (("base", (2021, 2022)), ("stress", (2023, 2025))):
        m[c]["annual"].update({k: -500 for k in bad})
        m[c]["net"] = 1000
    g = grade(m)
    assert g.positive_years == 2
    assert not g.tests[1] and not g.tests[2]


@pytest.mark.parametrize(
    "values,fraction",
    [
        ((6, 6, 6, 6, 0, 0), F(0)),
        ((5, 5, 5, 5, 4, 4), F(4, 5)),
        ((0, 10, 5, 5, 5, 5), F(5, 6)),
        ((2, 2, 2, 2, 5, 5), F(3, 5)),
        ((12, 15, 2, 3, 10, 5), F(1)),
    ],
)
def test_lower_sample_weight(values, fraction):
    m = example()
    m["stress"].update(counts=dict(zip(map(str, YEARS), values)), trades=sum(values))
    assert coverage(m["stress"], YEARS) == fraction
    assert grade(m).value == 100 * fraction
    assert grade(m, mode="complete").value == 100 * int(fraction == 1)
    assert grade(m, mode="unweighted").value == 100


def test_equal_families():
    scores = {k: F(100 * int(k.startswith("B"))) for k in COMMON}
    assert average(scores) == F(100, 3)
    assert average(scores, equal=True) == 50
    assert average(scores, omit="breakout") == 0


def test_ties_sort_before_rounding():
    r = Ranking({}, {"c": F(10), "a": F(10), "z": F(10000001, 1000000)})
    assert r.order == ("z", "a", "c")


def test_cannot_skip_market_or_rule():
    grid = grid_from(archived())
    r = rank(grid)
    assert len(r.take) == N == 5
    del grid[PRODUCTS[0]]["B0"]
    with pytest.raises(ValueError, match="FAMILIES"):
        rank(grid)
    del grid[PRODUCTS[0]]
    with pytest.raises(ValueError, match="COMPLETE_UNIVERSE"):
        rank(grid)


def test_mask_and_incomplete_calendar():
    assert masks(PRODUCTS) == 1023
    with pytest.raises(ValueError, match="MARKET_MASK"):
        masks([PRODUCTS[0]] * 2)
    with pytest.raises(ValueError, match="OBSERVED_DATES"):
        sample([dict(day="2021-01-04")], (2021,))


@pytest.mark.parametrize("key", ["over_cap", "margin_call", "incomplete"])
def test_unusable_account(key):
    m = example()
    m["stress"][key] = 1
    with pytest.raises(ValueError, match="UNUSABLE_ACCOUNT"):
        grade(m)


def test_missing_year_postings():
    m = example()
    del m["base"]["annual"][2021]
    with pytest.raises(ValueError, match="YEAR_TOTAL"):
        grade(m)
