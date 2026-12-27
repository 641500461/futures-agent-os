import pytest
from focus_rules import DAYS, PP
from focus_walk import panel
from focus_audit import post
from spread_account import operate, metrics
from test_focus_placebo import proposal


@pytest.mark.parametrize("case", ["base", "stress", "thin", "double"])
def test_trade_on_last_holding_day_cannot_reuse_slot(case):
    events = [
        proposal(0, 1, 110000, [-30000, 35000]),
        proposal(1, -1, 104000, [93000]),
        proposal(2, 1, 150001, [12000]),
    ]
    rows = [dict(day=d, markets={PP: dict(event=e, codes=["F0"])}) for d, e in zip(DAYS[:3], events, strict=True)]
    data = panel(rows, PP)
    account = operate(data, case, "F0", 1500)
    record = dict(key="F0", tier=1500, metrics={case: metrics(account)})
    table = post(rows, PP, record, {}, case)
    assert table["daily"] == account.net and table["status"] == {0: "trades", 1: "occupied", 2: "budget"}
    record["metrics"][case]["dd"] += 1
    with pytest.raises(ValueError, match="DAILY_POSTINGS"):
        post(rows, PP, record, {}, case)
