"""Exercise the full weekly receipt writer with four archived weeks, without a data connection."""

from __future__ import annotations

import csv
from datetime import date, datetime
from decimal import Decimal

from market_scope import HERE, read
import retry_watch
import weekly_pp_budget
import weekly
import weekly_series


def test_interrupted_real_history_matches_one_pass_including_holiday(tmp_path, monkeypatch):
    for module in (weekly_series, weekly):
        monkeypatch.setattr(module, "BRIDGE", date(2022, 9, 19))
        monkeypatch.setattr(module, "FIRST_SCORE", date(2022, 9, 19))
        monkeypatch.setattr(module, "FIRST_FRIDAY", date(2022, 9, 23))
    monkeypatch.setattr(retry_watch, "SINCE", "2022-09-19")
    monkeypatch.setattr(weekly_pp_budget, "STUDY_START", "2022-09-19")
    batches = read(HERE / "weekly-test.json.gz")
    ends = sorted(batches)
    now = datetime.fromisoformat("2022-10-15T00:05:00+08:00")
    calls = []

    def load(begin, end):
        calls.append((begin, end))
        return batches[end]

    def disrupt(begin, end):
        if end == ends[2]:
            raise TimeoutError
        return load(begin, end)

    def offline(*args):
        raise AssertionError("No new source reads expected")

    direct, resumed = tmp_path / "direct", tmp_path / "resumed"
    for root in (direct, resumed):
        weekly.replace(root / "enabled.json", weekly.ENABLE)
    assert weekly.cycle(direct, now, load)["state"] == "CURRENT"
    expected = [("2022-09-19", ends[0]), ("2022-09-21", ends[1]), ("2022-09-23", ends[2]), ("2022-09-23", ends[3])]
    assert calls == expected
    calls.clear()
    result = weekly.cycle(resumed, now, disrupt)
    assert result["state"] == "ERROR" and result["through"] == ends[1] and result["days"] == 10
    assert len(list((resumed / "weeks").iterdir())) == 2
    holiday = weekly.cycle(resumed, now, load, limit=1)
    assert holiday["state"] == weekly.STALE and holiday["added"] == [] and holiday["days"] == 10
    final = weekly.cycle(resumed, now, load)
    assert final["state"] == "CURRENT" and final["through"] == ends[3] and final["days"] == 15
    assert weekly.cycle(resumed, now, offline) == final
    assert weekly.cycle(resumed, now, offline, verify=True) == dict(state="VERIFIED", through=ends[3], days=15)
    assert calls == expected

    files = [
        "status.json",
        "weekly.md",
        "weekly-changes.csv",
        "weekly-retry.csv",
        "priority.csv",
        "priority-capacity.csv",
        "priority-pp-risk.csv",
        "priority-pp-signals.csv",
    ]
    files.extend("weeks/" + d + ".json.gz" for d in ends)
    for name in files:
        assert (direct / name).read_bytes() == (resumed / name).read_bytes()
    with (resumed / "weekly-changes.csv").open(encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    assert len(records) == 4 * 72 * 4
    holiday_rows = [r for r in records if r["周五"] == ends[2]]
    assert len(holiday_rows) == 72 * 4
    assert sum(bool(r["持仓起日"]) for r in holiday_rows if r["情景"] == "基础") == 8
    for row in holiday_rows:
        for name in ("交易日数", "本周手续费元", "本周滑点元", "本周净变化元", "开仓", "平仓"):
            assert Decimal(row[name]) == 0
    assert sum(int(r["平仓"]) for r in records if r["情景"] == "基础") == 37
