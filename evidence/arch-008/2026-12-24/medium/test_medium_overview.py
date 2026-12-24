"""A trade in two books is not two unique market events."""

from medium_overview import unique_events, distinct_breaches, typical, positive


def test_direction_and_opening_have_different_denominators():
    a = dict(contract="DCE.pp2109", p="DCE.pp", entry=1, exit=3, side=1, why="stop", net=-100200, breach=1)
    b = {**a, "side": -1, "net": 90000, "breach": 0, "why": "time"}
    c = {**a, "contract": "DCE.pp2201", "entry": 6, "exit": 7}
    groups = [{"orders": [a, c]}, {"orders": [b]}, {"orders": [a]}]
    assert unique_events(groups) == [4, 2, 3, "2.000", 3, 3, 1, 0, 0]
    assert len(distinct_breaches(groups)) == 2
    assert unique_events([{"orders": []}]) == [0, 0, 0, "", 0, 0, 0, 0, 0]


def test_median_per_account_and_prior_year_cutoff():
    assert typical([105, 106]) == "1.055" and typical([-1, -2]) == "-0.015"
    assert typical([]) == ""
    a = dict(annual={"2024": -1, "2025": 1, "2026": 4})
    assert not positive(a) and positive(a, 2026)
