"""Paired PP risk research with a fresh common start and unmodified existing accounts."""

from collections import Counter
import csv
from io import StringIO
from copy import deepcopy

from test_weekly import sample, KEY, P, FRIDAY, AFTER
from weekly_priority import PP, CORN, FUEL
import weekly
from weekly_capacity import decide, run, cap_for
from weekly_pp_budget import report, STUDY_START, TOTALS, TRACES

MONDAY = "2026-12-28"
ENDS = [FRIDAY, "2027-01-01"]


def signal(day, risk=120000, name=PP, duration=1, closed=True, pnl=4000):
    p, key = name.split("/")
    e = sample(True)[0]["events"][P][KEY]
    e.update(risk=risk, products=[p], months=[p + "2701"])
    leg = e["paths"]["base"]
    leg.update(through=MONDAY if duration == 2 else day, marks=[[pnl]] + [[0] for _ in range(duration - 1)])
    if not closed:
        leg.update(reason="open", costs=[[100, 0, 101, 0, 500, 0, 2]])
    return {"day": day, "events": {p: {key: e}}}


def records(body):
    return list(csv.DictReader(StringIO(body.decode("utf-8-sig"))))


def test_shadow_ceiling_uses_both_constraints_and_only_pp():
    for name in [PP, CORN, FUEL]:
        assert cap_for(name, 100_000_000, False) == 100000
    for name in [CORN, FUEL]:
        assert cap_for(name, 100_000_000, True) == 100000
        row = signal(FRIDAY, 100001, name)
        assert decide(row, (name,), False, False, Counter(), expanded=True) is None
    assert cap_for(PP, 110_000_000, True) == 150000
    assert cap_for(PP, 99_999_999, True) == 149999
    assert cap_for(PP, 0, True) == 0
    assert cap_for(PP, -1, True) == 0
    assert decide(signal(FRIDAY, 150000), (PP,), False, False, Counter(), expanded=True).cap == 150000
    assert decide(signal(FRIDAY, 150001), (PP,), False, False, Counter(), expanded=True) is None
    row = signal(FRIDAY)
    row["events"][P]["band"]["reserve"] = 100_000_001
    assert decide(row, (PP,), False, False, Counter(), expanded=True) is None


def test_pp_comparison_has_matched_start_and_no_lookback_trades():
    assert STUDY_START == FRIDAY
    history = [signal("2026-12-24", 50000), signal(FRIDAY)]
    before = deepcopy(history)
    lines, table, events = report(history, [FRIDAY])
    assert history == before
    values = records(table)
    assert len(values) == 8 and len(records(events)) == 8
    assert all(z["交易日"] == FRIDAY for z in records(events))
    for z in values:
        expanded = z["聚丙烯预算"] == "0.15%"
        assert int(z["累计开仓"]) == int(expanded)
        assert int(z["本周聚丙烯预算拦截"]) == int(not expanded)
        assert z["含浮动净额元"] == (("27.80" if z["成本"] == "基础" else "15.56") if expanded else "0.00")
    assert "0.15%" in "\n".join(lines)
    lines, table, events = report([], [])
    assert not records(table) and not records(events) and "尚无" in "\n".join(lines)


def test_pp_cross_week_holiday_close_and_no_future_fee():
    head = [signal(FRIDAY, closed=False)]
    full = [signal(FRIDAY, duration=2), signal(MONDAY)]
    a = report(head, [FRIDAY])
    b = report(full, ENDS)
    assert records(a[1]) == records(b[1])[:8]
    assert records(a[2]) == [z for z in records(b[2]) if z["周五"] == FRIDAY]
    x = [q for q in records(b[1]) if q["组合"] == "仅聚丙烯" and q["成本"] == "基础" and q["聚丙烯预算"] == "0.15%"]
    assert [q["本周净变化元"] for q in x] == ["34.00", "-6.20"]
    assert x[0]["未平仓浮动元"] == "34.00" and x[1]["累计已实现元"] == "27.80"
    assert x[1]["累计开仓"] == "1"
    assert any(q["结果"] == "持仓跳过" for q in records(b[2]))
    h = report(head, ENDS)
    assert all(z["本周净变化元"] == "0.00" for z in records(h[1])[8:])


def test_mix_counts_displaced_corn_without_changing_corn_risk():
    v = signal(FRIDAY)
    v["events"].update(signal(FRIDAY, 90000, CORN)["events"])
    h, table, events = report([v], [FRIDAY])
    events = [z for z in records(events) if z["组合"] == "三条共用" and z["成本"] == "基础"]
    assert [z["结果"] for z in events if z["规则"] == CORN] == ["成交", "同日冲突"]
    assert [z["结果"] for z in events if z["规则"] == PP] == ["超预算", "成交"]
    assert run([v], [FRIDAY], (PP, CORN, FUEL), True, "base")[FRIDAY]["blocked"] == 1


def test_budget_uses_own_equity_after_loss_and_tracks_gap():
    first = signal(FRIDAY, pnl=-155000)
    second = signal(MONDAY, risk=150000)
    z = run([first, second], ENDS, (PP,), False, "base", expanded=True)[ENDS[-1]]
    assert z["breach"] == 1 and z["opened"] == 1 and z["blocked"] == 1


def test_missing_or_early_week_has_no_manufactured_pnl(tmp_path):
    weekly.replace(tmp_path / "enabled.json", weekly.ENABLE)

    def failed(*args):
        raise AssertionError("No earlier fetch")

    from datetime import datetime

    now = datetime.fromisoformat("2026-12-24T19:00:00+08:00")
    assert weekly.cycle(tmp_path, now, failed)["state"] == "WAITING"
    assert not records((tmp_path / TOTALS).read_bytes()) and not records((tmp_path / TRACES).read_bytes())
    assert "0.15%" in (tmp_path / "weekly.md").read_text()
    assert weekly.cycle(tmp_path, AFTER, failed, verify=True)["days"] == 0


def test_weekly_text_separates_missing_rule_no_signal_and_empty_week():
    rows = [
        signal("2026-12-24"),
        {"day": FRIDAY, "events": {P: {"band": 0}}},
        {"day": MONDAY, "events": {P: {}}},
    ]
    body = "\n".join(report(rows, ENDS)[0])
    assert "本周 1 个交易日，0 日可判断，0 个信号" in body
    assert "累计 2 个交易日，1 日可判断，0 个信号" in body
    assert "尚无信号可比较两档预算" in body
    assert "本周 0 个交易日" in "\n".join(report(rows, ENDS + ["2027-01-08"])[0])
    assert "尚无信号可比较两档预算" not in "\n".join(report([], [])[0])


def test_weekly_text_separates_budget_and_fill_and_ignores_other_markets():
    a = signal(FRIDAY)
    a["events"][P]["band"]["paths"]["base"] = "band"
    a["events"].update(signal(FRIDAY, 80000, CORN)["events"])
    b = signal(MONDAY)
    rows = [a, b]
    body = "\n".join(report(rows, ENDS)[0])
    assert "本周 1 个交易日，1 日可判断，1 个信号" in body
    assert "累计 2 个交易日，2 日可判断，2 个信号" in body
    assert "两档同时检查预算 2 次" in body
    assert "只在 0.15% 档通过预算 2 次，其中开仓 1 次" in body
    assert "价格越界 1 次" in body
    assert "新增 1 笔，移除 0 笔" in body


def test_weekly_text_counts_occupied_day_as_a_different_opportunity():
    rows = [signal(FRIDAY, duration=2), signal(MONDAY, 50000)]
    body = "\n".join(report(rows, ENDS)[0])
    assert "两档同时检查预算 1 次" in body
    assert "只在 0.15% 档通过预算 1 次，其中开仓 1 次" in body
    assert "新增 1 笔，移除 1 笔" in body
    assert "尚无信号可比较两档预算" not in body


def test_both_budgets_admit_or_both_reject_without_implying_equality():
    for risk in (80000, 200000):
        body = "\n".join(report([signal(FRIDAY, risk)], [FRIDAY])[0])
        assert "两档同时检查预算 1 次" in body
        assert "尚无仅因放宽预算而通过的信号" in body
        assert "新增 0 笔，移除 0 笔" in body


def test_budget_relief_is_not_a_fill_when_margin_or_volume_is_missing():
    a = signal(FRIDAY)
    a["events"][P]["band"]["reserve"] = 100_000_001
    b = signal(MONDAY)
    b["events"][P]["band"]["paths"]["base"] = "empty"
    body = "\n".join(report([a, b], ENDS)[0])
    assert "只在 0.15% 档通过预算 2 次，其中开仓 0 次" in body
    assert "无量 1 次" in body and "保证金不足 1 次" in body
    assert "新增 0 笔，移除 0 笔" in body
