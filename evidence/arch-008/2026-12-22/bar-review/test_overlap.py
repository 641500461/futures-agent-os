"""Chronology, trading-day limits and the linked subset of the screened replay."""

from copy import deepcopy
import gzip
import json

import pytest

from audit import read
from overlap import ARCHIVE, HERE, aligned, outcome
from test_screen import fake


def test_entry_belongs_to_a_trigger_not_just_a_date():
    trial = fake(day="2026-12-17")["arms"]["RANGE_BREAKOUT"]["trials"]["180"]
    trial["rejections"] = {"ENTRY_BAND": 1}
    at = trial["trade"]["time"]
    assert outcome("2026-12-16T21:30:00+08:00", "SHORT", trial, "40") == ("REJECTED", None)
    assert outcome("2026-12-17T14:00:00+08:00", "LONG", trial, "40") == ("LIMIT", None)
    assert outcome(at, "LONG", trial, "40")[1]["1"] == "40"
    with pytest.raises(ValueError, match="DIFFERENT_TRIGGER"):
        outcome(at, "SHORT", trial, "40")
    with pytest.raises(ValueError, match="DAILY_RETURN"):
        outcome(at, "LONG", trial, "0")
    trial["trade"]["status"] = "UNRESOLVED"
    assert outcome(at, "LONG", trial, None) == ("UNRESOLVED", None)
    assert outcome(at, "LONG", trial, None, prior_halt=True) == ("HALTED", None)
    with pytest.raises(ValueError, match="RESUMED"):
        outcome(at, "LONG", trial, "0", prior_halt=True)


def test_original_and_fresh_read_cannot_drift_from_frozen_receipts():
    inputs = json.loads(gzip.decompress(ARCHIVE.read_bytes()))
    results, repeat, retained = read("results.json"), read("repeat.json"), read("retained.json")
    rows = json.loads(gzip.decompress((HERE / "derived.json.gz").read_bytes()))["rows"]
    cases = aligned(inputs, results, rows, repeat, retained)
    assert len(cases) == 15
    subset = [c["paths"]["180"][1] for c in cases if c["old"] == "DEFER" and c["paths"]["180"][0] == "CLOSED"]
    assert len(subset) == 5 and sum(float(v["1"]) > 0 for v in subset) == 1
    changed = deepcopy(inputs)
    case = cases[0]
    del changed["slots"][case["name"]][case["day"]][case["at"]]
    with pytest.raises(ValueError, match="INCOMPLETE_GRID"):
        aligned(changed, results, rows, repeat, retained)
