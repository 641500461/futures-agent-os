"""Execution subsets preserve opportunity timing. Exact attribution includes interactions."""

from functools import lru_cache
from itertools import combinations
from math import factorial

import pytest

from protect_rules import PRODUCTS, PP, CU, HOG, HERE, read
from protect_lag import FULL, WIDTH, FIELDS, OUTPUT, SHIFTS, STARTS, blend, delayed, increments
from protect_book import panel, operate, summary
from protect_cross import SCOPE, FUNDED
from protect_labels import table


def test_permutations_share_interaction_in_equal_parts():
    records = {
        i: {k: int(bool(i & 1)) * 120 + int((i & 3) == 3) * 50 - 10 * int(bool(i & 4)) for k in FIELDS}
        for i in range(FULL + 1)
    }
    assert WIDTH == 120
    out = increments(records)
    for field in FIELDS:
        assert out[PP][field] == 145 * WIDTH
        assert out[CU][field] == 25 * WIDTH
        assert out[HOG][field] == -10 * WIDTH
    records.pop(3)
    with pytest.raises(ValueError, match="ALL_SUBSETS"):
        increments(records)


@lru_cache(maxsize=1)
def saved():
    return panel(), read(OUTPUT), read(FUNDED)


@pytest.mark.parametrize("clock", SHIFTS)
def test_identical_intents_only_selected_opening_changes(clock):
    x, a, cash = saved()
    q = delayed(x, clock)
    z = blend(x, q, 2)
    assert z.signals[CU] is q.signals[CU]
    assert all(z.signals[p] is x.signals[p] for p in PRODUCTS if p != CU)
    for day, after in zip(x.signals[CU], z.signals[CU], strict=True):
        for k, e in (day or {}).items():
            assert after[k] == {**e, "paths": {"base": e["paths"][clock]}}
    for y in STARTS:
        for key, s in a[str(y)].items():
            book = s[clock]
            m = book["states"]
            assert len(m) == 32
            old = cash[str(y)][key]
            assert m[0]["net"] == old["stress"]["net"]
            assert m[FULL]["net"] == old[SHIFTS[clock]]["net"]
            t = summary(operate(z, SCOPE[key], "stress", first=y), True)
            assert m[2]["net"] == t["net"] and m[2]["tail"] == t["after_both"]
            # Independent exact weight for each possible predecessor set.
            for i, p in enumerate(PRODUCTS):
                num = 0
                for size in range(5):
                    for subset in combinations([j for j in range(5) if j != i], size):
                        left = sum(1 << j for j in subset)
                        num += factorial(size) * factorial(4 - size) * (m[left | (1 << i)]["net"] - m[left]["net"])
                assert num == book["increments"][p]["net"]
    assert len(table(HERE / "lag-summary.csv")) == 36
    assert len(table(HERE / "lag-effects.csv")) == 180
