from collections import Counter
import pytest

from spread_source import DAYS
from spread_stability import days252, drivers, post
from spread_account import Panel, matched
from spread_eval import summarize
from test_spread_account import offer


def test_all_rolling_endpoints():
    days = DAYS[:400]
    changes = [25] * 399 + [-20000]
    a = days252(days, changes)
    assert a["count"] == 149 and a["positive"] == 148
    assert a["start"] == days[148] and a["end"] == days[-1] and a["weakest"] == 251 * 25 - 20000
    assert days252(days[:252], changes[:252])["count"] == 1
    with pytest.raises(ValueError):
        days252(days[:251], changes[:251])


def test_separate_postings_explain_tier_differences():
    p = "DCE.pp"
    a = [offer(0, [25000, 69000], 110000), offer(1, [11000]), offer(2, [-120000])]
    tape = Panel(DAYS[:3], {"Q1": a})
    archive = [dict(day=d, markets={p: dict(signals={"Q1": q})}) for d, q in zip(DAYS[:3], a, strict=True)]
    small, low = summarize(tape, None, Counter(), {}, "low", "Q1", 1000)
    large, high = summarize(tape, None, Counter(), {}, "high", "Q1", 1500)
    for case in ("base", "stress"):
        original = post(archive, p, small, case, {})
        changed = post(archive, p, large, case, {})
        assert len(original.over) == 1 and not changed.over
        assert original.decisions[DAYS[0]] == "预算拦截"
        assert changed.decisions[DAYS[1]] == "持仓占用"
        row = matched(low[case], high[case])
        d = drivers(original, changed, row)
        assert len(d) == 2 and d[0][1] == "新增" and d[1][1] == "挤掉" and sum(v[3] for v in d) == 83000
    small["daily"][0][1] += 100
    with pytest.raises(ValueError, match="POSTED_MARKS"):
        post(archive, p, small, "base", {})
