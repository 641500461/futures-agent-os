"""The vectorized exposure engine must reproduce the sequential cash account."""

from math import comb
import pytest

from rotation_universe import BIT, TOTAL, FOCUS, PLAN, members, evaluate, adding, rank
from rotation_rules import PRODUCTS, DAYS, PP, HOG, CU, market
from rotation_breadth import compete
from rotation_walk import Panel
from test_rotation_breadth import sample


def fixture():
    days = DAYS[:3]
    data = {}
    for i, p in enumerate(PRODUCTS):
        v = sample(p, 10000 * (-1 if i % 2 else 1), 100000 + i * 10000, 600 if i % 3 else 645, 2)
        v["paths"]["base"]["marks"] = [[-2000], [v["paths"]["base"]["marks"][1][0] + 2000]]
        if p == PP:
            v["paths"]["base"] = "band"
        next_one = sample(p, 40000, 100000)
        next_one["paths"]["base"].update(
            through=days[1], start=market.minute(days[1], 630), end=market.minute(days[1], 635)
        )
        data[p] = Panel(days, {"B2": (v, next_one, None)})
    return data


@pytest.mark.parametrize("c", ["base", "stress"])
def test_every_subset_on_synthetic_books(c):
    x = fixture()
    pooled = evaluate(x, "B2", c)
    for mask, ref in pooled.items():
        book, _ = compete(x, members(mask), "B2", "small", c)
        assert all(ref[k] == book.metric[k] for k in ref)
    assert pooled[BIT[PP]]["trades"] == 1
    assert set(members(FOCUS)) == {PP, HOG, CU} == set(PLAN["anchor"])
    assert len(pooled) == TOTAL == 1023


def test_sizes_not_optimized():
    rows = evaluate(fixture(), "B2", "base")
    assert [rank(rows, k)["n"] for k in range(1, 11)] == [comb(10, k) for k in range(1, 11)]
    assert rank(rows, 10)["full"] == [0, 1]
    for p in PRODUCTS:
        v = adding(rows, p)
        assert v["n"] == 511 and v["better"] + v["equal"] <= v["n"] and v["efficient"] <= v["better"]
        assert (v["anchor"] is None) == (p in members(FOCUS))
    with pytest.raises(ValueError, match="MASKS"):
        evaluate(fixture(), "B2", "base", [1, 1])


@pytest.mark.parametrize("loss,breach", [(400000, 0), (500000, 1)])
def test_actual_progressive_equity_sizes_next_entry(loss, breach):
    days = DAYS[:2]
    one = sample(CU, -loss, 400000)
    two = sample(CU, 40000, 499999)
    two["paths"]["base"]["through"] = days[1]
    x = {CU: Panel(days, {"T0": (one, two)})}
    values = evaluate(x, "T0", "base", [BIT[CU]])[BIT[CU]]
    assert values["trades"] == 1 and values["net"] == -loss - 400 and values["breach"] == breach
