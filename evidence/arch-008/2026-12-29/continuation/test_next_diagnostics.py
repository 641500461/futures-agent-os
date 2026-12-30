"""Distinguish the supplementary calendar attribution from the sealed 24-rule set."""

import csv
from collections import Counter
from datetime import datetime, date

import next_rules as s
import next_breaks as capture
import next_closing as close
import next_calendar_stress as study
import next_output as display
from next_eval import SUMMARY, evaluate_gate, later


def read_table(file):
    with file.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_all_reopenings_counted_once():
    items = capture.archive()
    assert len(items) == 55
    q = read_table(close.GAPS)
    assert len(q) == len({r["reopen"] for r in q}) == 413
    values = Counter()
    for r in q:
        duration = datetime.fromisoformat(r["reopen"]) - datetime.fromisoformat(r["close"])
        assert duration.total_seconds() == 60 * int(r["minutes"])
        values[r["kind"]] += int(r["delta"])
    assert values == {"exchange": 2645000, "morning": 585000, "recess": -1145000}
    late = [row for row in q if int(row["minutes"]) > 1440]
    assert len(late) == 18 and sum(int(row["delta"]) for row in late) == -200000
    worst = min(late, key=lambda x: int(x["delta"]))
    assert (worst["close"], worst["reopen"], int(worst["delta"])) == ("2024-04-30T15:00", "2024-05-06T09:00", -980000)
    assert worst["stop_at_open"] == "1"


def test_calendar_does_not_rewrite_screening():
    initial = s.read(SUMMARY)
    payload = s.read(study.OUT)
    assert payload["descriptive"] and not payload["promotion_eligible"]
    assert set(payload["accounts"]) == set(capture.CODES)
    assert initial["selected"] == initial["qualified"] == []
    assert set(display.CALENDAR_CODES).isdisjoint(initial["accounts"])
    for q in payload["accounts"].values():
        assert q["gate"] == evaluate_gate(q)
        assert q["later"] == later(q["late"])
        assert not q["gate"]["full"]
        assert set(q["metrics"]) == set(q["recent"]) == set(q["late"]) == set(s.CASES)
        assert len(q["windows"]["ledger"]["stress"]) == 1195
    assert study.concise(payload["accounts"]) == s.read(study.PANEL)


def test_increment_concentration():
    q = s.read(close.OUT)["accounts"]["2021"]["stress"]
    assert q["H"]["calendar"] == 1
    assert q["H"]["ex2024"] == q["C05"]["ex2024"]
    assert q["H"]["net"] - q["C05"]["net"] == 884910
    assert q["F"]["net"] == q["B"]["net"] == 9753944
    assert q["F"]["dd"] == q["B"]["dd"] == 1112008
    assert q["F"]["impact"]["released"] == -299704
    assert q["F"]["impact"]["fixed"] == 230082
    pre = s.read(study.OUT)["accounts"]["F"]
    assert pre["early"] == ["check_net"] and pre["later"] == []
    assert pre["recent"]["stress"]["after_both"] == -1347836
    assert pre["rolling"]["2021"]["stress"]["positive"] == 1019


def test_exit_clock_and_ledgers():
    rows = read_table(study.ORDERS)
    totals = Counter()
    for row in rows:
        if row["reason"] == "calendar":
            d = datetime.fromisoformat(row["close"])
            assert d.hour == 14 and d.minute == 45
            i = s.DAYS.index(d.date().isoformat())
            assert i in capture.BLOCKS[row["policy"]]
            if row["policy"] == "F":
                assert date.fromisoformat(s.DAYS[i]).weekday() == 4
        assert int(row["gross"]) - int(row["fee"]) - int(row["slip"]) == int(row["net"])
        assert int(row["planned"]) <= int(row["budget"]) and int(row["quantity"]) == 1
        totals[row["policy"], row["cost"]] += int(row["net"])
    for k, u in s.read(study.OUT)["accounts"].items():
        for c in s.BOTH:
            assert u["metrics"][c]["net"] == totals[k, c]
