"""Check yearly replays independently of the screening decision and rolling windows."""

import csv
import pytest
import next_years as annual


@pytest.fixture(scope="module")
def observations():
    with annual.OUT.open(encoding="utf-8-sig", newline="") as f:
        records = list(csv.DictReader(f))
    by = {(r["account"], r["cost"], r["period"], r["year"]): r for r in records}
    assert len(by) == len(records) == 1196
    return by


def test_decline_recovery_and_last_touch():
    days = list("ABCDEFG")
    assert annual.troughs(days, [4, 0, -3, 3, 0, -2, 4]) == dict(dd=3, peak="B", trough="C", recovered="D")
    assert annual.troughs(days, [-7, 8, 2, -2, -1, -1, -5]) == dict(dd=9, peak="C", trough="G", recovered="")
    assert annual.troughs(days, [-7, 8, 2, -2, -1, -1, -1]) == dict(dd=7, peak="initial", trough="A", recovered="B")
    assert annual.troughs(days, [0] * 7) == dict(dd=0, peak="", trough="", recovered="")


def test_periods_and_paired_accounts(observations):
    for (_, c, period, year), u in observations.items():
        b = observations[u["anchor"], c, period, year]
        n = sum(day.startswith(year) for day in annual.DAYS)
        assert int(u["sessions"]) == (len(annual.DAYS) - n if period == "skip" else n)
        assert int(u["net"]) == int(u["gross"]) - int(u["fee"]) - int(u["slip"])
        assert int(u["exposed_sessions"]) == int(u["nights"]) + int(u["trades"]) <= int(u["sessions"])
        for field in ("net", "dd", "nights"):
            assert int(u["delta_" + field]) == int(u[field]) - int(b[field])
        for field in ("peak", "trough", "recovered"):
            d = u[field]
            if d not in ("", "initial"):
                assert d in annual.DAYS
                assert period == "all" or d.startswith(year) == (period == "only")


def test_full_stress_against_year_blocks(observations):
    def matched(code, kind):
        return [observations[code, "stress", kind, str(y)] for y in annual.YEARS]

    cal = "audit-F"
    assert sum(int(a["delta_net"]) > 0 for a in matched(cal, "only")) == 2
    assert sum(int(a["delta_dd"]) < 0 for a in matched(cal, "only")) == 5
    assert max(int(a["delta_dd"]) for a in matched(cal, "skip")) == -1022114
    assert min(int(a["ex3"]) for a in matched(cal, "skip")) == 59584
    assert int(observations[cal, "stress", "skip", "2025"]["delta_net"]) == -3027816
    assert all(int(i["delta_dd"]) < 0 for i in matched("CU5", "only"))
    assert all(int(i["delta_dd"]) > 0 for i in matched("AV+PP4", "only"))
    assert int(observations["AV+PP4", "stress", "skip", "2026"]["delta_net"]) == -423600
    assert max(int(i["ex3"]) for i in matched("FL+CF2", "skip")) < 0
