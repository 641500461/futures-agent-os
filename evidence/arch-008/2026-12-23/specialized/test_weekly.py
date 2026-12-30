"""No SDK connection. Drive exchange-week continuity, balance and failure recovery with small fixtures."""

from __future__ import annotations
from copy import deepcopy
from datetime import date, datetime
import fcntl
import pytest

from market_scope import read
from weekly_series import FIRST_FRIDAY, required_weeks, last_closed
from cashbook import operate, price
from types import SimpleNamespace
import weekly

P = "DCE.pp"
KEY = "pp_box"
FRIDAY = "2026-12-25"
DAYS = ["2026-12-24", FRIDAY, "2026-12-28"]
AFTER = datetime.fromisoformat("2026-12-26T00:00:00+08:00")
TWO = datetime.fromisoformat("2027-01-02T00:00:01+08:00")


def sample(done):
    leg = dict(
        start=1,
        end=5 if done else 3,
        reason="time" if done else "open",
        gap=0,
        tie=0,
        thin=0,
        through=DAYS[2 if done else 1],
        margin=999,
        worst=-900,
        costs=[[100, 120 * int(done), 101, 121 * int(done), 500, 500 * int(done), 2]],
        marks=[[3000], [-1000]] + ([[2000]] if done else []),
    )
    item = dict(products=[P], months=[P + "2701"], side=1, risk=9000, reserve=9900, paths={"base": leg, "delay": leg})
    return [{"day": d, "events": {P: {KEY: item if j == 0 else 0}}} for j, d in enumerate(DAYS[: 3 if done else 2])]


def read_fixture(left, end):
    data = sample(end > FRIDAY)
    if end == FRIDAY:
        assert left == "2026-12-22"
        data = [{"day": "2026-12-22", "events": {}}, {"day": "2026-12-23", "events": {}}] + data
    else:
        assert left == "2026-12-24"
    return {"series": data, "coverage": {}}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(weekly, "HERE", tmp_path)
    monkeypatch.setattr(weekly, "signature", lambda: {"local": "test"})
    weekly.replace(tmp_path / "collection.json", {"lineage": {"local": "test"}})
    weekly.replace(tmp_path / "enabled.json", weekly.ENABLE)
    return tmp_path


def test_utc_friday_boundary_and_order():
    assert FIRST_FRIDAY == date.fromisoformat(FRIDAY)
    friday = datetime.fromisoformat("2026-12-25T15:59:59+00:00")
    assert last_closed(friday).isoformat() == "2026-12-18"
    assert not required_weeks(None, friday)
    assert required_weeks(None, AFTER) == [FRIDAY]
    assert required_weeks(None, TWO) == [FRIDAY, "2027-01-01"]
    assert required_weeks(FRIDAY, TWO) == ["2027-01-01"]
    assert required_weeks(None, datetime.fromisoformat("2027-01-04T12:00:00+08:00")) == [FRIDAY, "2027-01-01"]


def test_no_optin_no_source_and_busy(home, tmp_path):
    def fail(*args):
        pytest.fail("unnecessary market call")

    assert weekly.cycle(tmp_path / "absent", AFTER, fail)["state"] == "DISABLED"
    assert weekly.cycle(home, datetime.fromisoformat("2026-12-25T23:00:00+08:00"), fail)["state"] == "WAITING"
    with (home / "weekly.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert weekly.cycle(home, AFTER, fail)["state"] == "BUSY"
    (home / "PAUSE").touch()
    assert weekly.cycle(home, AFTER, fail)["state"] == "PAUSED"


def test_extend_and_idempotent_when_exactly_due(home):
    result = weekly.cycle(home, AFTER, read_fixture)
    assert result["through"] == FRIDAY and result["days"] == 2 and result["first"] == DAYS[0]
    path = home / "weeks" / (FRIDAY + ".json.gz")
    earlier = path.read_bytes()
    a = read(path)
    assert a["context"] == ["2026-12-22", "2026-12-23"] and len(a["snapshot"]) == 72
    first = a["snapshot"][P + "/" + KEY]["base"]
    assert first["net"] == 1400 and first["realized"] == 0 and first["mark"] == 1400 and first["costs"] == 600
    assert weekly.cycle(home, AFTER, lambda *_: pytest.fail())["through"] == FRIDAY
    assert weekly.cycle(home, TWO, read_fixture)["days"] == 3
    assert earlier == path.read_bytes()
    next_one = read(home / "weeks/2027-01-01.json.gz")
    assert next_one["added"] == [DAYS[-1]]
    last = next_one["snapshot"][P + "/" + KEY]["base"]
    assert last["mark"] == 0 and last["realized"] == last["net"] == 2780 and last["closed"] == 1
    assert next_one["snapshot"][P + "/" + KEY]["combined"]["net"] == 4000 - 2000 - 2 * (101 + 121)
    assert weekly.cycle(home, TWO, verify=True)["state"] == "VERIFIED"
    assert weekly.read_series(home)[1] == sample(True)


def test_stale_corrected_mark_cannot_advance(home):
    assert weekly.cycle(home, TWO, read_fixture, limit=1)["state"] == weekly.STALE

    def bad(left, end):
        data = read_fixture(left, end)
        data["series"][0]["events"][P][KEY]["paths"]["base"]["marks"][1][0] += 1
        return data

    assert weekly.cycle(home, TWO, bad)["state"] == "ERROR"
    assert weekly.read_series(home)[0] == FRIDAY
    assert not (home / "weeks/2027-01-01.json.gz").exists()
    assert weekly.cycle(home, TWO, read_fixture)["through"] == "2027-01-01"


def test_holidays_are_not_missing_and_recovery(home):
    calls = []

    def empty(left, end):
        calls.append((left, end))
        if end != FRIDAY and len(calls) == 2:
            raise ConnectionError("transient read error")
        return dict(series=[], coverage={})

    assert weekly.cycle(home, TWO, empty)["through"] == FRIDAY
    assert weekly.cycle(home, TWO, empty)["days"] == 0
    assert len(calls) == 3 and calls[-1] == calls[-2] and weekly.read_series(home) == ("2027-01-01", [])


def test_denial_stops_with_no_external_message(home):
    def denied(*_):
        raise RuntimeError("permission denied private fixture")

    assert weekly.cycle(home, TWO, denied)["state"] == "BLOCKED"
    assert weekly.cycle(home, TWO, lambda *_: pytest.fail())["state"] == "BLOCKED"
    assert "private fixture" not in (home / "status.json").read_text()
    assert not (home / "weeks").exists()


def test_never_read_future_for_rejections():
    class Future(dict):
        def __getitem__(self, k):
            raise AssertionError("unadmitted observation")

    s = sample(True)
    t = s[0]["events"][P][KEY]
    t["risk"] = 100001
    t["paths"] = Future()
    assert operate(s, P, KEY).stages["budget"] == 1
    t["risk"] = 10
    t["reserve"] = 100000001
    assert operate(s, P, KEY).stages["capital"] == 1


def test_per_leg_stress_and_combined_pnl():
    r = deepcopy(sample(True)[0]["events"][P][KEY]["paths"]["base"])
    r["costs"].append([120, 55, 121, 57, 1000, 1000, 4])
    r["marks"] = [[3000, -500], [-1000, 250], [2000, -200]]
    r["thin"] = 1
    leg = SimpleNamespace(**r)
    actual = price(leg, "stress")
    assert actual.net == 3550 - (101 + 121) * 2 - (121 + 57) * 4 - 6000
    assert price(leg, "base").net == 3550 - 395 - 3000
    assert price(leg, "combined") == actual
    assert sum(actual.pnl) == actual.net
    assert price(leg, "thin").net == min(0, price(leg, "base").net)


def test_unresolved_invalidates_book():
    data = sample(True)
    data[0]["events"][P][KEY]["paths"]["base"] = "unresolved"
    assert operate(data, P, KEY).metric["incomplete"]
    with pytest.raises(ValueError, match="UNMARKABLE"):
        operate(data, P, KEY, weekly=True)


def test_supplementary_retry_uses_later_start_one_matching_attempt_and_no_change_to_original():
    from retry_watch import compare, csv_bytes

    data = sample(True)
    retained = deepcopy(data)
    assert compare(data)["policies"][P + "/" + KEY]["base"]["first"]["closed"] == 0
    assert data == retained
    event = data[0]["events"][P][KEY]
    event["paths"]["delay"]["marks"] = [[1000], [3000]]
    event["paths"]["base"] = "empty"
    data[1]["events"][P][KEY] = event
    results = compare(data)
    actual = results["policies"][P + "/" + KEY]["base"]
    assert actual["repeat"] == 1 and actual["first"]["net"] == 0
    assert actual["retry"]["net"] == 2780 and actual["retry"]["closed"] == 1
    assert results["dates"] == 2 and len(csv_bytes(results).splitlines()) == 141
    assert data[1]["events"][P][KEY]["paths"]["base"] == "empty"


def test_unreadable_forward_inputs_fail_without_writing_a_week(home, monkeypatch):
    monkeypatch.setattr(weekly, "signature", lambda: {"local": "changed"})
    result = weekly.cycle(home, AFTER, lambda *_: pytest.fail())
    assert result["state"] == "ERROR" and result["through"] is None and not (home / "weeks").exists()


def test_interrupted_checkpoint_recovered_from_last_whole_receipt(home):
    weekly.cycle(home, AFTER, read_fixture)
    weekly.replace(home / "status.json", {"through": None})
    (home / "weeks" / ".partial-unfinished").write_bytes(b"unfinished")
    assert weekly.cycle(home, TWO, read_fixture)["days"] == 3
    assert len(list((home / "weeks").glob("*.json.gz"))) == 2
    assert weekly.cycle(home, TWO, verify=True)["days"] == 3


def test_change_file_separates_weekly_cash_from_cumulative_settlements(home):
    import csv

    result = weekly.cycle(home, TWO, read_fixture)
    assert result["added"] == [DAYS[-1]]
    with (home / "weekly-changes.csv").open(encoding="utf-8-sig") as src:
        table = list(csv.DictReader(src))
    assert len(table) == 2 * 72 * 4
    assert all(None not in t and None not in t.values() for t in table)
    first, last = [t for t in table if t["标识"] == KEY and t["情景"] == "基础"]
    assert first["本周净变化元"] == "14.00" and first["本周手续费元"] == "1.00"
    assert first["开仓"] == "1" and first["平仓"] == "0" and first["持仓起日"] == DAYS[0]
    assert last["本周净变化元"] == "13.80" and last["本周手续费元"] == "1.20"
    assert last["累计净额元"] == "27.80" and last["浮动变化元"] == "-14.00"
    assert last["开仓"] == "0" and last["平仓"] == "1" and last["持仓起日"] == ""
    assert last["累计已实现去前三笔元"] == "0.00"
    assert "本周开仓 0 笔，平仓 1 笔" in (home / "weekly.md").read_text()


def test_no_activity_without_a_new_session(home):
    from week_changes import difference
    from cashbook import track

    ref = track(sample(False))[P + "/" + KEY]["base"]
    assert not any(difference(ref, ref, []).values())
    bad = dict(ref, net=ref["net"] + 1, mark=ref["mark"] + 1)
    with pytest.raises(ValueError, match="HOLIDAY_DELTA"):
        difference(bad, ref, [])
    weekly.cycle(home, AFTER, lambda *_: {"series": [], "coverage": {}})
    assert "无新增交易日" in (home / "weekly.md").read_text()


def test_all_weekly_rejection_codes_balance_with_entries():
    from cashbook import track
    from week_changes import difference

    seq = sample(True)
    v = seq[0]["events"][P][KEY]
    for code, value in [("band", "band"), ("empty", "empty"), ("budget", 100001), ("capital", 100000001)]:
        obj = deepcopy(v)
        if code in ("band", "empty"):
            obj["paths"] = {"base": value, "delay": value}
        else:
            obj["risk" if code == "budget" else "reserve"] = value
        seq[1]["events"][P][KEY] = obj
        a = track(seq)[P + "/" + KEY]["base"]
        assert a["occupied_signals"] == 1 and a[code] == 0
        b = track(seq[1:])[P + "/" + KEY]["base"]
        delta = difference(b, {}, DAYS[1:])
        assert delta[code] == delta["signals"] == 1 and not delta["opened"]


def test_weekly_counts_do_not_treat_missing_eligibility_as_an_idle_signal():
    from cashbook import track
    from week_changes import difference

    seq = sample(True)
    seq[0]["events"][P].pop(KEY)
    a = track(seq)[P + "/" + KEY]["base"]
    assert a["unavailable"] == 1 and a["idle"] == 2 and a["occupied"] == 0
    check = difference(a, {}, DAYS)
    assert not check["signals"] and not check["opened"]
    with pytest.raises(ValueError, match="DAYS_DELTA"):
        difference(dict(a, idle=3), {}, DAYS)


def test_historical_friday_projection_does_not_charge_or_mark_a_later_exit():
    from cashbook import track
    from week_replay import open_row

    raw = sample(True)
    values = [open_row(raw[i], 2 - i, DAYS[1]) for i in range(2)]
    leg = values[0]["events"][P][KEY]["paths"]["base"]
    assert leg["reason"] == "open" and leg["through"] == DAYS[1]
    assert leg["marks"] == [[3000], [-1000]]
    assert leg["costs"] == [[100, 0, 101, 0, 500, 0, 2]]
    assert track(values) == track(sample(False))
    assert raw[0]["events"][P][KEY]["paths"]["base"]["through"] == DAYS[2]
