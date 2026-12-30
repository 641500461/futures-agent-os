"""Crowding and interaction attribution cannot create P&L or change the original funding rules."""

from functools import lru_cache
from itertools import combinations
from math import factorial

import pytest

from protect_rules import PRODUCTS, PP, CU, HOG, CF, HERE, read
from protect_cross import SCOPE, FUNDED, ATTR
from protect_book import panel, operate, summary
from protect_lag import FULL, WIDTH, FIELDS
from protect_contributions import FLAGS, OUTPUT, paired, restrict, STARTS, BOTH, row
from protect_labels import table


def test_subsets_keep_funding_and_time_priority():
    spec = SCOPE["SA-CFS-HS-opposite"]
    assert restrict(spec, FULL) == spec
    assert not restrict(spec, 0).rules
    assert restrict(spec, FULL ^ FLAGS[CU]) == spec.without(CU)
    assert restrict(spec, FLAGS[HOG] | FLAGS[PP]).rules == (spec.rules[0], spec.rules[2])
    with pytest.raises(ValueError, match="MARKET_BITS"):
        restrict(spec, 32)


def test_interaction_does_not_count_the_independent_effect_twice():
    states = []
    for mask in range(FULL + 1):
        profit = 37 * bool(mask & FLAGS[PP]) + 5 * bool(mask & FLAGS[HOG]) - 11 * bool(mask & FLAGS[CU])
        if mask & FLAGS[PP] and mask & FLAGS[CU]:
            profit -= 8 if mask & FLAGS[HOG] else 4
        states.append({k: profit for k in FIELDS})
    for name, stats in paired(states, PP, CU).items():
        assert stats == dict(total=-48, positive=0, negative=8, low=-8, high=-4)
        assert stats == paired(states, CU, PP)[name]
    with pytest.raises(ValueError, match="INTERACTION_PAIR"):
        paired(states, CU, CU)


@lru_cache(maxsize=1)
def records():
    return read(OUTPUT), read(FUNDED), read(ATTR)


@pytest.mark.parametrize("y", STARTS)
@pytest.mark.parametrize("c", BOTH)
def test_incremental_accounting_against_independent_weights_and_all_dropouts(y, c):
    archive, old, attrs = records()
    sets = archive[str(y)][c]
    assert len(sets) == 8 and sum(bool(item["copper"]) for item in sets.values()) == 6
    for n, rec in sets.items():
        states = rec["states"]
        assert len(states) == 32 and len(rec["pairs"]) == 10
        assert not any(states[0].values()) and states[FULL] == row(old[str(y)][n][c])
        for p, bit in FLAGS.items():
            f = attrs[str(y)][c]["details"][n]["parts"][p]
            assert states[FULL ^ bit]["net"] == f["without"]
            assert states[FULL]["net"] - states[FULL ^ bit]["net"] == f["net"] - f["replacement"]
            for key in FIELDS:
                num = 0
                for degree in range(5):
                    for seq in combinations([FLAGS[q] for q in PRODUCTS if q != p], degree):
                        i = sum(seq)
                        num += factorial(degree) * factorial(4 - degree) * (states[i | bit][key] - states[i][key])
                assert num == rec["increments"][p][key]
        for k, value in states[FULL].items():
            assert sum(r[k] for r in rec["increments"].values()) == value * WIDTH
        for code, r in rec["copper"].items():
            assert r["tail"] == r["net"] - r["best_year_profit"] - r["next_three"]
            assert r["net"] - states[FULL]["net"] == sum(t[-1] for t in r["added"]) - sum(t[-1] for t in r["lost"])
            if code == "absent":
                assert r["cu"] == 0 and r["net"] == states[FULL ^ FLAGS[CU]]["net"]
            if code == "skip":
                assert any(a[0] == CU and a[1] == "SHFE.cu2408" for a in r["lost"])


def test_copper_single_miss_is_different_from_allocating_no_slots_to_copper():
    sets = records()[0]["2023"]["stress"]
    x = panel()
    for n, rec in sets.items():
        if not rec["copper"]:
            continue
        q = rec["copper"]
        assert q["full"]["tail"] > 0 > q["skip"]["tail"] and q["skip"]["net"] > 0
        assert q["absent"]["tail"] > 0
        b = operate(x, SCOPE[n].without(CU), "stress", first=2023)
        assert row(summary(b, True)) == rec["states"][FULL ^ FLAGS[CU]]
    assert len(table(HERE / "contributions.csv")) == 160
    assert len(table(HERE / "interactions.csv")) == 320
    assert len(table(HERE / "cu-absence.csv")) == 72
    changes = table(HERE / "cu-reallocation.csv")
    assert len(changes) == 1202 and all(len(r["开仓"]) == len(r["平仓"]) == 16 for r in changes)


def test_shared_book_attribution_keeps_directions_and_concentration_checks_separate():
    archive = records()[0]
    for y in STARTS:
        for name, rec in archive[str(y)]["stress"].items():
            if not rec["copper"]:
                continue
            inc = rec["increments"]
            assert inc[PP]["net"] > 0 and inc[PP]["drawdown"] < 0 and inc[PP]["tail"] > 0
            assert inc[CU]["tail"] < 0 and inc[CU]["drawdown"] > 0
            if y == 2023:
                assert (inc[CU]["net"] > 0) == ("-CA-" in name)
                assert rec["states"][FULL ^ FLAGS[HOG]]["tail"] < 0
                assert rec["states"][FULL ^ FLAGS[CF]]["tail"] < 0
    copper = archive["2023"]["stress"]["SA-CFS-HS-two"]["copper"]
    assert sorted(t[-1] for t in copper["skip"]["added"]) == [-146504, 23600]
    assert sorted(t[-1] for t in copper["absent"]["added"]) == [23600, 29600]
    assert copper["absent"]["tail"] == 1467022
    assert copper["full"]["net"] - copper["absent"]["net"] == 72884
