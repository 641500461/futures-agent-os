"""Priority is a reporting view. It must not replace the frozen fuel comparison or reset cash weekly."""

import csv
from datetime import datetime
from io import StringIO

import pytest

from market_scope import HERE, read
import retry_watch
import weekly
import weekly_series
from weekly_priority import view, accounts
from cashbook import track
from test_weekly import sample, P, KEY

FUEL = "SHFE.fu/fu_pp"
PP = "DCE.pp/band"
CORN = "DCE.c/retake"


def example():
    events = sample(True)
    signal = events[0]["events"][P][KEY]
    events[0]["events"] = {P: {"band": signal}}
    delay = {
        **signal["paths"]["delay"],
        "marks": [[-1000, 500], [2000, -200]],
        "costs": signal["paths"]["delay"]["costs"] * 2,
    }
    miss = dict(
        signal, products=["SHFE.fu", P], months=["SHFE.fu2701", P + "2701"], paths={"base": "band", "delay": delay}
    )
    events[1]["events"] = {"SHFE.fu": {"fu_pp": miss}}
    return events


def test_waiting_is_empty_with_correct_three_and_no_paper_profit():
    lines, body = view([], [], retry_watch.compare([]))
    assert len(list(csv.DictReader(StringIO(body.decode("utf-8-sig"))))) == 0
    message = "\n".join(lines)
    assert all(title in message for title in ("聚丙烯区间回摆", "玉米周区间收复", "燃料油相对聚丙烯", "2026-12-25"))
    assert "尚无" in message and "0.00" not in message


def test_fuel_prioritises_a_real_second_attempt_on_same_start_date():
    rows = example()
    out = accounts(rows)
    assert list(out) == [PP, CORN, FUEL]
    tr = out[FUEL]["base"]
    assert tr["days"] == 2 and tr["retried"] == 1 and tr["closed"] == 1
    assert tr["original"] == 0 and tr["net"] == 1300 - 2 * (100 + 120 + 1000)
    assert out[PP]["base"]["net"] == 4000 - (100 + 120 + 1000)
    assert out[FUEL]["stress"]["net"] == 1300 - 2 * (2 * (101 + 121) + 2000)
    reports = [(rows[-1]["day"], [r["day"] for r in rows], track(rows))]
    other = retry_watch.compare(rows)
    other["policies"][FUEL]["base"]["retry"]["net"] += 1
    with pytest.raises(ValueError, match="PRIORITY_RETRY"):
        view(rows, reports, other)


def test_priority_survives_real_sessions_holiday_and_resume(tmp_path, monkeypatch):
    from datetime import date

    for module in (weekly_series, weekly):
        monkeypatch.setattr(module, "BRIDGE", date(2022, 9, 19))
        monkeypatch.setattr(module, "FIRST_SCORE", date(2022, 9, 19))
        monkeypatch.setattr(module, "FIRST_FRIDAY", date(2022, 9, 23))
    monkeypatch.setattr(retry_watch, "SINCE", "2022-09-19")
    data = read(HERE / "weekly-test.json.gz")
    now = datetime.fromisoformat("2022-10-15T00:05:00+08:00")
    weekly.replace(tmp_path / "enabled.json", weekly.ENABLE)

    def loader(start, end):
        return data[end]

    assert weekly.cycle(tmp_path, now, loader, limit=2)["state"] == weekly.STALE
    before = (tmp_path / "priority.csv").read_bytes()
    before_shared = (tmp_path / "priority-capacity.csv").read_bytes()
    assert weekly.cycle(tmp_path, now, loader)["state"] == "CURRENT"
    table = (tmp_path / "priority.csv").read_bytes()
    assert table.startswith(before)
    after_shared = (tmp_path / "priority-capacity.csv").read_bytes()
    assert (
        after_shared.startswith(before_shared)
        and len(list(csv.DictReader(StringIO(after_shared.decode("utf-8-sig"))))) == 24
    )
    values = list(csv.DictReader(StringIO(table.decode("utf-8-sig"))))
    for row in values:

        def n(key):
            return int(row["本周" + key])

        assert n("交易日") == sum(
            n(k) for k in ("占仓日", "条件不可用", "空仓无信号", "预算拦截", "保证金不足", "价格越界", "无量", "开仓")
        )
        assert n("信号") == sum(n(k) for k in ("持仓跳过信号", "预算拦截", "保证金不足", "价格越界", "无量", "开仓"))
        assert n("重试成交") <= n("发起重试")
    assert len(values) == 24 and {r["规则"] for r in values} == {PP, CORN, FUEL}
    for r in values:
        if r["周五"] == "2022-10-07":
            assert all(
                float(r[k]) == 0 for k in ("本周交易日", "本周开仓", "本周平仓", "本周净变化元", "本周费用及滑点元")
            )
    assert weekly.cycle(tmp_path, now, loader, verify=True)["state"] == "VERIFIED"
    assert (tmp_path / "weekly.md").read_text().index("优先跟踪") < (tmp_path / "weekly.md").read_text().index(
        "## 上轮保留规则"
    )


def test_breakdown_identifies_each_reason_and_accounts_for_both_quotes():
    rows = example()
    signal = rows[0]["events"][P]["band"]
    rows[1]["events"][P] = {"band": signal}
    rows[2]["events"][P] = {"band": signal}
    more = (
        None,
        0,
        dict(signal, risk=100001),
        dict(signal, reserve=10**9),
        dict(signal, paths={"base": "band", "delay": "band"}),
        dict(signal, paths={"base": "empty", "delay": "empty"}),
    )
    for j, a in enumerate(more, 1):
        rows.append({"day": f"2027-01-{j:02d}", "events": {P: {"band": a}}})
    rows[-1]["events"]["SHFE.fu"] = {"fu_pp": dict(signal, paths={"base": "empty", "delay": "band"})}
    result = accounts(rows)
    group = result[PP]["base"]["reasons"]
    assert group == dict(
        signals=7,
        occupied_signals=2,
        occupied=2,
        unavailable=1,
        idle=1,
        budget=1,
        capital=1,
        band=1,
        empty=1,
        retries=0,
    )
    other = result[FUEL]["base"]["reasons"]
    assert other["retries"] == 2 and other["signals"] == 2 and other["band"] == 1
    assert result[FUEL]["base"]["retried"] == 1
