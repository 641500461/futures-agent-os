"""Check the full grid, matched differences and post-hoc classification without introducing order authority."""

from functools import lru_cache
from itertools import combinations

import pytest
from protect_cross import (
    PLAN,
    AXES,
    SCOPE,
    CONTROL,
    STORE,
    ATTR,
    FUNDED,
    FAMILY,
    FIVE,
    contrasts,
    assemble,
    sensitivity,
)
from protect_rules import PP, CU, HOG, CF, Y, PRODUCTS, read
from protect_book import SPECS, SCENARIOS, panel, operate, summary
from protect_eval import BOTH, STARTS, verdict, RESULT


def test_design_counts_and_matches():
    assert FAMILY == 316 == 2 * (89 + 72 - 3) and len(SCOPE) == 72 and len(CONTROL) == 3
    assert assemble(("SA", "CA", "HT", "two")).name == PLAN["probe"]
    for name, spec in SCOPE.items():
        assert tuple(p for p, k, t in spec.rules) == PRODUCTS
        assert spec.tier == 5000 and spec.slots in (1, 2)
        p, cu, h, c, d = spec.rules
        assert p[0] == PP and p[2] == 1500 and cu[0] == CU and h[0] == HOG
        assert (c, d) == ((CF, "FC", 5000), (Y, "YC", 5000))
        if name in CONTROL:
            expected = SPECS[FIVE, CONTROL[name]]
            assert spec.rules == expected.rules and spec.slots == expected.slots and spec.opposite == expected.opposite
    contrasts_list = list(contrasts())
    assert len(set(contrasts_list)) == len(contrasts_list) == 186
    for axis, u, v, left, right in contrasts_list:
        a = left.split("-")
        b = right.split("-")
        assert [q for q, left_key, right_key in zip(AXES, a, b, strict=True) if left_key != right_key] == [axis]
        assert a[AXES.index(axis)] == u and b[AXES.index(axis)] == v


@lru_cache(maxsize=1)
def saved():
    return read(STORE), read(ATTR), read(FUNDED), read(RESULT), panel()


@pytest.mark.parametrize("y", STARTS)
@pytest.mark.parametrize("c", BOTH)
def test_repriced_cash_and_exclusions(y, c):
    study, audits, cash, original, x = saved()
    key = "metrics" if y == 2021 else "recent"
    year = str(y)
    accounts = study["accounts"]
    assert len(accounts) == 72 and study["family"] == 316
    assert set(audits[year][c]["details"]) == set(SCOPE)
    records = audits[year][c]
    scores = {n: m[c] for n, m in cash[year].items()}
    checks = sensitivity(scores, records["details"])
    assert checks["groups"] == records["groups"] and checks["pairs"] == records["pairs"]
    for n, row in accounts.items():
        assert set(row[key]) == set(SCENARIOS)
        assert row["gate"] == verdict(row)
        a = records["details"][n]
        m = row[key][c]
        assert scores[n] == m
        assert sum(d["net"] for d in a["parts"].values()) == m["net"]
        assert a["skips"]["observed"] == m["net"] and len(a["skips"]["trials"]) == 10
        assert sum(t["removed"] for t in a["skips"]["trials"]) == a["skips"]["signals"]
        assert all(d["without"] + d["net"] - m["net"] == d["replacement"] for d in a["parts"].values())
        assert a["resilient"] == all(d["without"] > 0 and d["without_clean"] for d in a["parts"].values())
        if n in CONTROL:
            assert row[key] == original["accounts"][FIVE][CONTROL[n]][key]
        if n in CONTROL or n == PLAN["probe"]:
            spec = SCOPE[n]
            assert summary(operate(x, spec, c, first=y), True) == m
            left = operate(x, spec.without(HOG), c, first=y)
            assert a["parts"][HOG]["without"] == sum(left.net)
    assert sum(len(v) for v in study["all_bounds"][year].values()) == 161


def test_all_annual_exclusion_pairs_remove_one_member_only():
    for spec in SCOPE.values():
        for a, b in combinations(PRODUCTS, 2):
            assert set(spec.without(a).rules) != set(spec.without(b).rules)
