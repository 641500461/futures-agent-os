"""Matched protection diagnostic. Both sides may lose on the same entry even with no spread."""

from medium_protection import compare_stops, aggregate
from test_medium_book import leg, row, PP
import pytest


def pair():
    f = {"h+main": leg([-3200]), "h-main": leg([-3200]), "w+main": leg([6500]), "w-main": leg([-6500])}
    t = dict(
        p=PP,
        contract="DCE.pp2201",
        path="h+main",
        side=1,
        entry=1,
        fast=False,
        before=100000000,
        cap=100000,
        net=-3700,
        risk=60000,
    )
    return row(PP, 1, f, risk=60000), t


def test_counterfactual_wider_win_can_be_unfunded():
    entry, t = pair()
    x = compare_stops(entry, t)
    assert not x["eligible"] and x["hour"]["voted"] == x["hour"]["opposite"] < 0
    assert x["wide"]["voted"] == 6000
    entry.checks[1][0] = 100000
    y = compare_stops(entry, t)
    assert y["eligible"] and aggregate([x, y], "hour")[1:5] == [2, 0, 2, 0]
    assert aggregate([x, y], "wide")[1:5] == [0, 2, 0, 0]


def test_changed_time_fails_the_pair_even_if_both_directions_match():
    entry, t = pair()
    for k in ("w+main", "w-main"):
        entry.paths[k] = entry.paths[k]._replace(start_minute=2)
    with pytest.raises(ValueError):
        compare_stops(entry, t)
