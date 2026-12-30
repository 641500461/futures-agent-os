"""Check annual isolation, comparability and closed-week continuity of the supplementary diagnostics."""

from __future__ import annotations
from types import SimpleNamespace
from copy import deepcopy
from datetime import date, timedelta
import pytest

from cashbook import operate
from entry_diagnostics import retry, second_attempt
from execution_diff import reason
from loss_review import classify
from market_scope import HERE, PRODUCTS, read
from rehearsal import FRIDAYS, append
from reserve_review import calibrate, gap, protect
from retry_analysis import detail, columns, describe
from subbar_compare import revised
from test_weekly import P, KEY, sample
import retry_watch


def test_actual_holiday_preserves_even_the_unscored_retry_positions(monkeypatch):
    # Use only the archived four weeks. Never write to, or read, the live cursor.
    monkeypatch.setattr(retry_watch, "SINCE", "2022-09-19")
    seq = []
    history = []
    data = read(HERE / "weekly-test.json.gz")
    for friday in FRIDAYS:
        seq, _ = append(seq, friday, lambda a, b: data[b])
        history.append(retry_watch.compare(seq))
    assert [r["dates"] for r in history] == [5, 10, 10, 15]
    assert history[1] == history[2]
    assert all(len(r["policies"]) == 70 for r in history)
    rows = [r["base"] for r in history[-1]["policies"].values()]
    assert sum(v["repeat"] for v in rows) == 8
    assert sum(v["first"]["closed"] for v in rows) == 36
    assert sum(v["retry"]["closed"] for v in rows) == 43
    assert all(v["retry"]["realized"] + v["retry"]["mark"] == v["retry"]["net"] for v in rows)


def test_reserve_stays_unknown_until_thirty_distinct_dates_and_never_uses_future_marks():
    ref = sample(True)[0]["events"][P][KEY]
    ref["paths"]["base"]["marks"] = [[-10000], [-3500], [500]]
    with pytest.raises(ValueError, match="LATER_LOSS"):
        gap(ref, 2026)
    assert gap(ref, 2027) == 13000 + 2000 + 2 * (101 + 121) - 9000
    records = [
        {"day": (date(2026, 7, 1) + timedelta(days=i)).isoformat(), "events": {P: {KEY: ref, "pp_stack": ref}}}
        for i in range(30)
    ]
    assert calibrate(records[:-1], P, 2027)["single"]["amount"] is None
    result = {q: calibrate(records, q, 2027) for q in PRODUCTS}
    assert result[P]["single"] == dict(amount=gap(ref, 2027), observed_dates=30, invalid=False)
    new = protect([dict(day="2027-01-04", events={P: {KEY: ref}})], {"2027": result})
    assert new[0]["events"][P][KEY]["risk"] == ref["risk"] + gap(ref, 2027)
    incomplete = deepcopy(records[0])
    incomplete["events"][P][KEY]["paths"]["delay"] = "unresolved"
    assert calibrate([incomplete, *records], P, 2027)["single"]["amount"] is None
    with pytest.raises(ValueError, match="RESERVE_LOOKAHEAD"):
        calibrate([dict(day="2027-01-01", events={}), *records], P, 2027)


def test_retry_keeps_the_same_cost_basis_and_never_retries_unresolved():
    data = sample(True)
    event = data[0]["events"][P][KEY]
    event["paths"]["base"] = "band"
    alternative = retry(data)
    observed = second_attempt(data, alternative, P, KEY)
    for case in ("base", "stress"):
        a, b = (operate(s, P, KEY, case=case) for s in (data, alternative))
        diff = detail(a, b, observed[case], data, P, KEY)
        assert diff["primary"] == 0 and diff["new"] == diff["later"] == 1
        assert not diff["displaced"] and diff["later_pnl"] == b.metric["net"]
        assert len(describe(b.metric)) == len(columns(2026))
        with pytest.raises(ValueError, match="CASH_COMPONENTS"):
            describe({**b.metric, "net": 100})
    assert observed["stress"]["net"] < observed["base"]["net"]
    event["paths"]["base"] = "unresolved"
    assert operate(retry(data), P, KEY).incomplete


def test_subbar_replacement_only_changes_the_selected_path_and_rejects_duplicates():
    data = sample(True)
    ref = data[0]["events"][P][KEY]["paths"]
    edit = dict(day=data[0]["day"], product=P, key=KEY, case="base", update="empty")
    out = revised(data, [edit])
    other = out[0]["events"][P][KEY]["paths"]
    assert other["base"] == "empty" and other["delay"] == ref["delay"] and isinstance(ref["base"], dict)
    with pytest.raises(ValueError, match="DUPLICATE_EDIT"):
        revised(data, [edit, edit])
    with pytest.raises(ValueError, match="EDIT_OUTSIDE_SCOPE"):
        revised(data, [dict(edit, day="2026-01-04")])


def test_unexplained_overshoot_and_missing_liquidity_are_not_silently_accepted():
    trade = SimpleNamespace(leg=SimpleNamespace(reason="stop", gap=False))
    with pytest.raises(ValueError, match="UNEXPLAINED_SINGLE"):
        classify(trade, "single")
    trade.leg.gap = True
    assert classify(trade, "single") == "第一笔越过止损"
    assert reason(trade, None, {}, "empty") == "开仓首五分钟缺少共同成交"
    trade.leg.reason = "roll"
    assert classify(trade, "pair") == "换月等共同成交"
    trade.leg.reason = "open"
    with pytest.raises(ValueError, match="UNEXPLAINED_PAIR"):
        classify(trade, "pair")


def test_sign_comparison_waits_for_both_dates_and_charges_each_side_separately():
    from direction_review import replay, reconcile

    seq = sample(True)
    event = seq[0]["events"][P][KEY]
    event.update(reverse_risk=9000, reverse_reserve=10000, side=-1)
    event["paths"]["reverse"] = deepcopy(event["paths"]["base"])
    alt = event["paths"]["reverse"]
    alt.update(through=seq[1]["day"], marks=[[-3000], [1000]], end=3)
    seq[2]["events"][P][KEY] = event
    accounts = replay(seq, P, KEY, "base")
    assert all(a.stages == {"occupied": 2, "trades": 1} for a in accounts.values())
    assert [(a.orders[0].side, a.orders[0].end) for a in accounts.values()] == [(-1, 2), (1, 1), (1, 1), (-1, 2)]
    result, _ = reconcile(accounts, [], [])
    assert not result["both_sides"] and result["better"] == 1 and result["equal"] == 0
    assert accounts["short"].metric["net"] == 2780 and accounts["long"].metric["net"] == -3220


def test_sign_comparison_checks_both_ex_ante_budgets_before_paths():
    from direction_review import match

    event = dict(risk=100, reverse_risk=100001)
    assert match(event, 100_000_000) == "budget"
    event.update(reverse_risk=100, reserve=500, reverse_reserve=100_000_001)
    assert match(event, 100_000_000) == "capital"
    event.update(reverse_reserve=500, paths={"base": "band", "reverse": "empty"})
    with pytest.raises(ValueError, match="DIFFERENT_MATCH"):
        match(event, 100_000_000)
    event["paths"]["base"] = "unresolved"
    assert match(event, 100_000_000) == "unresolved"


def test_trade_inspection_includes_individual_costs_and_missing_five_minute_entries():
    from specialized_tables import legs, paired_review

    s = sample(True)
    a = operate(s, P, KEY)
    t = a.orders[0]
    assert legs(t) == [[4000, 100, 120, 500, 500]]
    assert paired_review(t, {0: t}, s, P, KEY)[2] == t.priced.net
    assert paired_review(t, {}, s, P, KEY) == "account"
    s[0]["events"][P][KEY]["paths"]["base"] = "empty"
    assert paired_review(t, {}, s, P, KEY) == "empty"


def test_csv_reconciliation_rejects_hidden_rounding_and_unpaid_slippage():
    from verify_exports import cash, cents

    assert cents("-1.52") == -152
    with pytest.raises(ValueError, match="ROUNDING"):
        cents("0.005")
    row = {"毛额元": "34.30", "净额元": "32.30", "手续费元": "1.00", "滑点元": "1.00"}
    assert cash(row) == 3230
    with pytest.raises(ValueError, match="NET_OF_COST"):
        cash({**row, "净额元": "33.30"})
