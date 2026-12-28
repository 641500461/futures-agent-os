"""Diagnostic guards on hypothetical data only. They never generate historical observations."""

from types import SimpleNamespace
import pytest
from rotation_rules import DAYS, PP, CU, HOG, RULES, market
from rotation_diagnostics import phase_counts, low_churn, regimes, drop_delivery, moved, vetoes
from rotation_eval import replay
from rotation_walk import Panel
from test_rotation_breadth import sample


def test_no_hidden_timing_choices():
    q = sample(CU, 10000)
    q["paths"].update(plus5="empty", plus10="band")
    x = Panel(DAYS[:1], {"B1": (q,)})
    assert moved(x, "B1", 0) is x
    for step, expect in [(5, "empty"), (10, "band"), (15, "band")]:
        assert moved(x, "B1", step).tables["B1"][0]["paths"]["base"] == expect
        assert isinstance(q["paths"]["base"], dict)
    with pytest.raises(ValueError, match="CLOCK_DELAY"):
        moved(x, "B1", 3)


def test_retest_census():
    one = dict(breakout=1, pre="2700", post="16000", narrow=True)
    fields = [one, dict(one, pre="6666", post="1!777"), dict(one, narrow=False), dict(one, breakout=0)]
    counts = phase_counts([dict(markets={CU: dict(facts=q)}) for q in fields])
    assert counts["all_initial"] == 3 and counts["narrow_invalid"] == 1 and counts["narrow_either"] == 1
    assert counts["all_both"] == 2 and counts["narrow_645"] == 1


def test_veto_releases_following_day():
    a = sample(CU, 10000, count=2)
    b = sample(CU, 30000)
    b["paths"]["base"].update(through=DAYS[1], start=market.minute(DAYS[1], 630), end=market.minute(DAYS[1], 635))
    x = Panel(DAYS[:2], {"B1": (a, b)})
    before = replay(x, CU, "B1-5000", "base")
    assert before.metric["trades"] == 1
    result = vetoes(x, "B1", "base", before)
    assert result[0]["net"] == 29600 and result[0]["excluded"] == 9600
    left = drop_delivery(x, before, CU, "B1-5000", "base")
    assert left["count"] == left["retraded"] == left["direct"] == 0


def test_regime_only_one_branch_counts():
    a = sample(HOG, -1000)
    b = sample(HOG, 30000)
    b["paths"]["base"].update(through=DAYS[1], start=market.minute(DAYS[1], 630), end=market.minute(DAYS[1], 635))
    x = Panel(DAYS[:2], dict(H0=(a, False), H1=(False, b), T1=(a, b)))
    rows = [dict(markets={HOG: dict(facts={"strong": v})}) for v in (True, False)]
    data = regimes(x, rows)
    assert data["sessions"]["to_H1"] == 1
    assert data["branches"]["base"]["H0"]["net"] == -1400
    assert data["branches"]["base"]["H1"]["net"] == 29600
    with pytest.raises(ValueError, match="STATE"):
        regimes(x, list(reversed(rows)))


def test_pp_cost_is_measured_not_inferred_from_age():
    x = Panel(DAYS[:2], {k: (sample(PP, 2000, count=2), sample(PP, 8000)) for k in RULES[PP]})
    data = low_churn(x)
    assert data["base"]["P1"]["cost"] == 400
    assert data["stress"]["P1"]["cost"] == 800
    assert data["base"]["P1"]["held"] == 1 and data["base"]["P1"]["eligible"] == 2
    assert data["base"]["P1"]["nights"] == 1 and data["base"]["P1"]["active"] == 2
    assert data["base"]["P1"]["avg_nights"] == 1


def test_zero_profit_years_not_dropped():
    x = Panel(DAYS[:1], {"B1": (None,)})
    mock = SimpleNamespace(metric=dict(net=0, annual={"2021": 0}), orders=[])
    out = drop_delivery(x, mock, CU, "B1-5000", "base")
    assert out["year"] == "" and out["contributions"] == {}
