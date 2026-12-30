"""Control comparisons must not discard unfavorable openings or mix in hypothetical cash."""

from copy import deepcopy
from dataclasses import replace
import pytest
from medium_book import run, Policy
from medium_contrasts import frozen_entry, classify, retention, clean_number
from test_medium_book import FIRST, PP, feed, row, leg


def test_opposite_uses_identical_entry_and_own_exit():
    item = row(PP, 1, {"h+main": leg([1500, 1000]), "h-main": leg([-780])})
    pos = frozen_entry(PP, item, "hour", 1, False)
    assert pos["voted"] == 2000 and pos["opposite"] == -1280 and pos["duration"] == 1
    assert pos["gross"] == 2500 and pos["cost"] == 500 and pos["net_stress"] < pos["voted"]
    item.paths["h-main"] = list(item.paths["h-main"])
    item.paths["h-main"][1] = 2
    with pytest.raises(ValueError):
        frozen_entry(PP, item, "hour", 1, False)


def test_risk_classification_is_by_actual_earlier_cash_and_occupancy():
    a = row(PP, 1, {"h+main": leg([-1500]), "h-main": leg([2000])})
    seq = feed({FIRST: {PP: a}, FIRST + 5: {PP: replace(a, checks=[[100000, 1000000], [200000, 2000000]])}})
    px = Policy(PP, "trend", "hour")
    b = run(seq, px, "base")
    assert b.metric["trades"] == 1 and b.metric["stages"]["budget"] == 1
    counters, entries = classify(seq, px, b)
    assert counters["budget"] == 1 and len(entries["trades"]) == len(entries["budget"]) == 1
    assert entries["trades"][0]["voted"] == b.metric["net"] and entries["budget"][0]["voted"] < 0
    assert clean_number(-1, 2) == "-0.0050" and clean_number(12, 0) == ""
    a.paths["h+main"] = leg([15] * 7)
    b = run(seq, px, "base")
    counters, entries = classify(seq, px, b)
    assert counters["held"] == 1 and counters["budget"] == 0 and entries["held"][0]["voted"] < 0


def test_filter_distinguishes_identical_and_replaced_trades():
    a = dict(p=PP, entry=1, side=-1, fast=True, stop="wide", exit=2, net=100)
    b = {**a, "entry": 3, "exit": 6, "net": -50}
    c = {**b, "fast": False, "exit": 7, "net": -60}
    s = retention([a, b], [deepcopy(a), c])
    assert s["same"] == 1 and s["added"] == s["dropped"] == 1
    assert s["delta"] == -10 and s["new_net"] == -60 and s["old_net"] == -50
    with pytest.raises(ValueError):
        retention([a], [{**a, "net": 99}])
    with pytest.raises(ValueError):
        retention([a, a], [a])
