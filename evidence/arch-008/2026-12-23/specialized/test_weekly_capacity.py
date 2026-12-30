"""A single position at any time. Every control starts at the later, common date."""

from __future__ import annotations
import csv
from io import StringIO
from copy import deepcopy
from test_priority import example
from weekly_capacity import report, run
from test_weekly import sample, P, KEY
from weekly_priority import PP, CORN


def test_shared_common_inception_and_second_attempt():
    rows = example()
    days = ["2026-12-25", "2027-01-01"]
    text, table = report(rows, days)
    assert "同一笔资金" in "\n".join(text)
    records = list(csv.DictReader(StringIO(table.decode("utf-8-sig"))))
    assert len(records) == 12
    assert all(v["累计开仓"] == "0" for v in records if v["组合"] != "三条允许重试")
    active = [v for v in records if v["组合"] == "三条允许重试" and v["成本"] == "基础"]
    assert [r["累计开仓"] for r in active] == ["1", "1"]
    assert [r["累计平仓"] for r in active] == ["0", "1"]
    assert [r["本周净变化元"] for r in active] == ["-17.00", "5.60"]
    assert active[-1]["含浮动净额元"] == "-11.40"
    assert active[0]["持仓合约"] and not active[1]["持仓合约"]


def test_position_stays_open_on_holiday_and_exit_day():
    rows = sample(True)
    old = rows[0]["events"][P][KEY]
    for row in rows:
        row["events"] = {P: {"band": old}, "DCE.c": {"retake": old}}
    ends = ["2026-12-25", "2027-01-01", "2027-01-08"]
    a = run(rows, ends, (PP, CORN), False, "base")
    assert a[ends[0]]["opened"] == 1 and a[ends[0]]["closed"] == 0
    assert a[ends[1]] == a[ends[2]]
    assert a[ends[1]]["closed"] == 1 and a[ends[1]]["held"] == 4 and a[ends[1]]["conflicts"] == 1
    assert a[ends[1]]["net"] == 2780
    copy = deepcopy(rows)
    copy[0]["events"][P]["band"] = dict(old, paths={"base": "band"})
    for r in copy[1:]:
        r["events"] = {}
    z = run(copy, ends, (PP, CORN), False, "base")
    assert z[ends[-1]]["opened"] == 0 and z[ends[-1]]["missed"] == 1


def test_missing_weeks_do_not_suggest_zero_profit():
    text, body = report([], [])
    assert "尚无" in "\n".join(text) and "0.00" not in "\n".join(text)
    assert not list(csv.DictReader(StringIO(body.decode("utf-8-sig"))))
