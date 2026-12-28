"""Single-position combination, timing, budget and annual replay invariants."""

from types import SimpleNamespace
import pytest

from five_rules import PP, CU, PRODUCTS, DAYS, YEARS, market
from five_train import decide_year
from five_book import Panel, operate, policy, check_sessions, accounts
from five_diagnostics import failure_set, matched_limits
from five_common import ledger, START, difference
from five_eval import FAMILY, PAIR_FAMILY


def event(p, i=START, *, path=None, risk=15000, cut=600, hold=0, profit=12540):
    head = market.minute(DAYS[i], cut + 15)
    if not path:
        path = dict(
            start=head,
            end=market.minute(DAYS[i + hold], 885),
            through=DAYS[i + hold],
            reason="time",
            marks=[[0]] * hold + [[profit]],
            costs=[[100, 100, 100, 100, 500, 500, 2]],
            margin=100000,
            gap=0,
            thin=0,
            tie=0,
            worst=0,
        )
    return dict(products=[p], months=[p + "2305"], side=1, cut=cut, risk=risk, reserve=500000, paths={"base": path})


def two(a, b, second=None, *, case="base"):
    events = {p: [None] * len(DAYS) for p in (PP, CU)}
    events[PP][START] = {"B2": a}
    events[CU][START] = {"B0": b}
    if second:
        events[CU][START + 1] = {"B0": second}
    j = []
    book = operate(Panel(tuple(DAYS), events), policy("first2", "anchor"), case, journal=j, first=2023)
    return book, j


def test_portfolio_uses_earlier_cut_before_risk_then_tie_breaks():
    b, _ = two(event(PP, cut=630), event(CU, risk=300000))
    assert b.orders[0].products == (CU,) and b.flow["competing"] == 1
    b, _ = two(event(PP), event(CU))
    assert b.orders[0].products == (PP,)
    b, _ = two(event(PP), event(CU, risk=11500))
    assert b.orders[0].products == (CU,)


@pytest.mark.parametrize("failure", ["band", "empty"])
def test_attempted_miss_cannot_reallocate_slot(failure):
    b, j = two(event(PP, path=failure), event(CU, cut=630))
    assert len(j) == 2 and not b.orders and b.flow[failure] == 1 and b.flow["competing"] == 1


def test_cannot_block_later_trade_using_unavailable_future_entry():
    k = event(PP, cut=630, risk=1)
    k.pop("paths")
    b, j = two(k, event(CU))
    assert len(j) == 2 and b.orders[0].products == (CU,)


@pytest.mark.parametrize("risk,chosen", [(150000, PP), (150001, CU)])
def test_primary_threshold_is_inclusive(risk, chosen):
    b, _ = two(event(PP, risk=risk), event(CU, cut=630))
    assert b.orders[0].products == (chosen,)
    assert b.flow["budget"] == int(chosen == CU)


def test_cash_start_and_no_reopening_on_exit_day():
    b, j = two(event(PP, hold=1), event(CU, cut=630), event(CU, START + 1, cut=630))
    assert len(b.orders) == 1 and j[-1][3:5] == ("held", 0)
    assert ledger(b)[:3] == [-600, 11940, 0]
    s, _ = two(event(PP, hold=1), event(CU, cut=630), case="stress")
    assert ledger(s)[:3] == [-1200, 11340, 0]
    b.net[0] += 1
    with pytest.raises(ValueError, match="DAILY"):
        ledger(b)


def test_losing_trade_can_exceed_cap_and_reduce_future_budget():
    b, _ = two(event(PP, profit=-150000), event(CU, cut=630), event(CU, START + 1, risk=500000))
    assert b.metric["breach"] == 1 and b.flow["budget"] == 1 and b.metric["over_cap"] == 0
    assert b.cash == 100000000 - 151200


def test_comparison_tracks_new_and_lost_trades():
    a, _ = two(event(PP), event(CU, cut=630))
    b, _ = two(event(PP, risk=180000), event(CU, cut=630, profit=-5800))
    d = matched_limits(a, b)
    assert (d["same"], d["extra"], d["missed"], d["delta"]) == (0, -7000, 11340, -18340)
    assert matched_limits(a, a)["same"] == 1
    delta, path = difference(a, b)
    assert a.orders[0].months != b.orders[0].months
    assert delta["delta"] == sum(path) == -18340
    assert delta["annual"]["2023"] == -18340 and delta["ex3"] == -18340


def test_annual_policy_refuses_missing_or_too_early():
    assert len(set(accounts())) == 71 == FAMILY // 2 and PAIR_FAMILY == 70
    years = {y: {"choices": {p: {"key": None} for p in PRODUCTS}} for y in YEARS[2:]}
    with pytest.raises(ValueError, match="ROLLING_DECISIONS"):
        policy("five", "rolling", {})
    q = policy("five", "rolling", years)
    assert all(day == {} for day in q.values())
    b = operate(Panel(DAYS, {}), q, "base")
    assert len(ledger(b)) == len(DAYS) - START and b.metric["trades"] == 0
    with pytest.raises(ValueError, match="CASH_START"):
        operate(Panel(DAYS, {}), q, "base", first=2022)
    with pytest.raises(ValueError, match="TRAINING_CUTOFF"):
        decide_year(2024, [dict(day=DAYS[0], markets={p: "warm" for p in PRODUCTS})])


def test_no_silent_missing_last_exit_quarter():
    cov = {p: dict(main_days=1, main_bars=15, main_5m=45) for p in PRODUCTS}
    check_sessions(cov, START, START + 1)
    cov[PP]["main_empty"] = 1
    with pytest.raises(ValueError, match="MISSING_ACTIVE_QUARTER"):
        check_sessions(cov, START, START + 1)


def test_removal_uses_net_contract_profit_after_excluding_best_year():
    def lot(i, m, v):
        return SimpleNamespace(begin=i, months=(m,), priced=SimpleNamespace(net=v))

    b = SimpleNamespace(
        days=("2024-01-03", "2025-01-02"),
        metric=dict(annual={"2024": 200, "2025": 30}),
        orders=[lot(0, "A", 200), lot(1, "B", 80), lot(1, "B", -100), lot(1, "C", 50)],
    )
    assert failure_set(b) == ("2024", {"C": 50})
