"""Only PP may share the original single slot. Neither placement implies an exit."""

from dataclasses import replace
from quality_rules import PP, CF, CU, Y, START, Signal, Terms
from quality_book import schedule
from quality_timing import contributions, dates


def try_entry(group, *products, mode="one"):
    core = Signal(1, PP, "AV", "core", "x", 645, -1, 28400, 830000, 500)
    t = Terms(2400, 22000, 0, -1, -1, -1)
    events = [replace(core, p=p) for p in products]
    return [a[3] for a in schedule(START, START, {}, group, mode, events, [], {s.key: t for s in events})]


def test_access_order_clock_and_risk():
    assert try_entry("incoming", PP, CF) == [1, 0]
    assert try_entry("incoming", CU, PP) == [1, 1]
    assert try_entry("release", PP, CU) == [1, 1]
    assert try_entry("release", CF, PP) == [1, 0]
    assert try_entry("shared", PP, CF, Y, mode="normal") == [5, 1, 0]
    assert try_entry("shared", CF, Y, PP, mode="normal") == [1, 0, 5]
    assert try_entry("shared", CF, CF, Y, CU) == [1, 0, 0, 0]
    assert try_entry("shared", PP, PP, mode="normal") == [5, 0]


def test_time_attribution_interactions_and_overlapping_windows():
    z = contributions([int(m & 3 == 3) * 8000 for m in range(32)])
    assert z["effects"][PP]["average"] == z["effects"][CU]["average"] == 4000
    assert z["effects"][PP]["solo"] == z["effects"][Y]["average"] == 0
    assert z["effects"][CU]["restored"] == -8000
    q = dates([-1] * 252)
    assert q["negative"] == 252 and len(q["separate"]) == 1 and q["common"][0] == q["common"][1]
    q = dates([-1] + [1] * 251 + [-1])
    assert len(q["separate"]) == 2 and not q["common"] and len(q["clusters"]) == 2
