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


def test_same_bar_stop_and_open_exit_have_different_value():
    from medium_overview import duration_cash
    from test_medium_book import leg, feed, row, FIRST, PP

    lower = leg([1000])
    data = feed({FIRST: {PP: row(PP, 1, {"h+fast": lower})}})
    base = dict(
        p=PP,
        contract="DCE.pp2109",
        begin=FIRST,
        path="h+main",
        entry=1,
        exit=2,
        why="stop",
        net=400,
        side=1,
        fast=False,
    )
    book = {"orders": [base], "matched": dict(advantage=-100, unchanged=1, worse=1, better=0)}
    values, rows = duration_cash(data, "sample", book)
    assert values["cash"] == values["same_bar"] == 1 and values["clock"] == values["same_net"] == 0
    assert len(rows) == 1 and rows[0][-1] == "-1.00"
    base.update(exit=5, net=500)
    book["matched"].update(advantage=0, unchanged=0, worse=0)
    values, rows = duration_cash(data, "sample", book)
    assert values["same_net"] == values["clock"] == 1 and values["cash"] == 0
