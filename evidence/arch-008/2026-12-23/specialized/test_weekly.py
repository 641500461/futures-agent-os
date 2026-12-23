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
