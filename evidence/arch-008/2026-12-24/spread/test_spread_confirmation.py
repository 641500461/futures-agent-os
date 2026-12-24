"""The prospective spread check must use strictly lagged, same-day-aligned inputs."""

import pytest

from spread_confirm_inputs import Prior, eligible, hedge, DECISION, REASONS
from spread_confirmation import split_risk, add
from spread_account import Panel, operate
from spread_source import DAYS
from test_spread_controls import paired

HOG = "DCE.lh"
CORN = "DCE.c"


def test_hedge_rejects_low_correlation_and_unequal_lots():
    x = list(range(60))
    assert hedge(1000, 500, x, x).reason == DECISION
    assert hedge(1000, 499, x, x).reason == REASONS[1]
    assert hedge(1000, 2000, x, x).reason == REASONS[2]
    assert hedge(1000, 1500, x, x[::-1]).reason == REASONS[2]
    assert hedge(1000, 1000, x, [0] * 60).reason == REASONS[2]
    assert hedge(1000, 1000, x, x[1:]).reason == REASONS[0]
    assert hedge(None, 500, x, x).reason == REASONS[0]


def test_known_plans_and_previous_sixty_returns_only():
    class Limit:
        def __getitem__(self, bounds):
            assert bounds == slice(2, 62)
            return list(range(60))

    tape = Prior({HOG: {62: 1200}, CORN: {62: 840}}, {HOG: Limit(), CORN: Limit()})
    assert eligible(tape, 62, HOG, "P2", 1, 2000, 0, 0).reason == DECISION
    for key in ("T1", "T2", "T3"):
        assert eligible(tape, 62, HOG, key, -1, 1199, 0, 0).reason == DECISION
        assert eligible(tape, 62, HOG, key, -1, 1200, 0, 0).reason == REASONS[3]
    for key in ("T4", "Q1", "Q2", "Q3", "Q4"):
        assert eligible(None, 62, HOG, key, -1, 1300, -3, -20).reason == DECISION
        for daily, weekly in ((0, -1), (-1, 0), (1, -1), (-1, 1)):
            assert eligible(None, 62, HOG, key, -1, 1300, daily, weekly).reason == REASONS[4]


def test_kept_original_and_filtered_books_are_different_questions():
    first = paired(0, [[0, -50], [-2500, 500]], [[0, 10000]])
    locked = paired(1, [[250000, 0]], [[0, 10000]])
    later = paired(2, [[15000, 1000]], [[0, 10000]])
    x = Panel(DAYS[:3], {"P2": [first, locked, later]})
    sample = operate(x, "base", "P2", 10000)
    kept = hedge(1000, 1000, list(range(60)), list(range(60)))
    rest = hedge(1000, 50, list(range(60)), list(range(60)))
    split = split_risk(sample, "base", {(HOG, "P2", 0): rest, (HOG, "P2", 2): kept})
    assert split["retained"]["trades"] == 1 and split["excluded"]["trades"] == 1
    assert split["retained"]["joint"] == sample.orders[1].priced.net
    tighter = operate(Panel(x.days, {"P2": [False, locked, later]}), "base", "P2", 10000)
    assert tighter.metric["net"] != split["retained"]["joint"] and tighter.metric["trades"] == 2
    paths = {}
    with pytest.raises(ValueError, match="COMMON_DATES"):
        add(paths, "bad", [1, 2])
    for tag in ("one", "two"):
        add(paths, tag, [0] * len(DAYS))
    assert len(paths) == 1 and list(paths.values()) == [["one", "two"]]
