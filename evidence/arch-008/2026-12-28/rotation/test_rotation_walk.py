"""Year truncation, hold-out and tied score contracts."""

from copy import deepcopy
import pytest

from rotation_rules import PRODUCTS, CU, PP, EQUAL, COMMON, DAYS, RULES
from rotation_walk import score, local, transfer, TRAIN_CASES, identity, train, Panel


def row(pnl):
    return {
        c: dict(trades=10, ex1=pnl, dd=200000, breach=0, over_cap=0, margin_call=0, incomplete=False)
        for c in TRAIN_CASES
    }


def test_exclusion_gate_is_per_scenario():
    sample = row(400000)
    assert score(sample) == 2
    sample["delay"]["ex1"] = 1
    assert score(sample).numerator == 1
    sample["stress"]["breach"] = 1
    assert score(sample) is None
    assert score(row(0)) is None


def test_peers_do_not_consume_target_and_can_abstain():
    pool = {p: {identity(k, EQUAL): row(0) for k in COMMON} for p in PRODUCTS if p != CU}

    def outcome():
        return transfer(CU, pool)["pick"]

    assert outcome() is None
    k = identity("T1", EQUAL)
    for i, p in enumerate(pool):
        pool[p][k] = row(100000)
        if i < 4:
            assert outcome() is None
        else:
            assert outcome() == k
    with pytest.raises(ValueError, match="HOLDOUT"):
        transfer(CU, pool | {CU: deepcopy(pool[PP])})


def test_peers_rank_coverage_first():
    pool = {p: {identity(k, EQUAL): row(0) for k in COMMON} for p in PRODUCTS if p != CU}
    for i, table in enumerate(pool.values()):
        table["T0-5000"] = row(200000 if i < 7 else 0)
        table["B1-5000"] = row(2000000 if i < 6 else 0)
    assert transfer(CU, pool)["pick"] == "T0-5000"


def test_local_may_not_switch_pp_tier():
    examples = {identity(k, 1500): row(0) for k in RULES[PP]}
    examples["B0-5000"] = row(5000000)
    assert local(PP, examples)["pick"] is None
    examples["P0-1500"] = row(100)
    examples["P1-1500"] = row(100)
    assert local(PP, examples)["pick"] == "P0-1500"


def test_future_calendar_not_accepted():
    with pytest.raises(ValueError, match="CUTOFF"):
        train(Panel(DAYS, {}), CU, 2025)
