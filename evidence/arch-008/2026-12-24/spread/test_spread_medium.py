"""A larger budget can both admit and displace trades in the older weekly rules."""

from spread_source import DAYS, START
from spread_medium import replay, contrast
from medium_source import INDEX, month, WEEK
from medium_data import Entry
from swing_paths import Result

PP = "DCE.pp"
ENTRY = INDEX["2021-08-02"]


class Forbidden(dict):
    def __getitem__(self, key):
        raise AssertionError("Priced a rejected candidate")


def offer(i, risk, marks, *, skip=False):
    path = Result("stop", 1, 2, 50, 50, 51, 50, 200, 200, 4000, -10, 0, 0, 0, 0, 1, marks)
    return Entry(
        month(PP, i),
        [[10000, 500000], [risk, 750000]],
        Forbidden() if skip else {"w+main": path},
        {"trend": (1, False)},
        "normal",
        {"z60": 0},
    )


def run(entries, tier, case="base"):
    return replay([(i, r, 1, False) for i, r in entries], PP, "trend", "wide", tier, case)


def test_old_budget_can_displace_a_smaller_trade():
    j = ENTRY + 5
    assert WEEK[ENTRY] and WEEK[j] and DAYS[j] == "2021-08-09"
    rows = [(ENTRY, offer(ENTRY, 120000, [-5000] * 6)), (j, offer(j, 90000, [50000]))]
    a = run(rows, 1000)
    b = run(rows, 1500)
    assert a.flow["budget"] == b.flow["held"] == 1
    assert a.metric["net"] == 49500 and b.metric["net"] == -30500
    assert contrast(a.account, b.account) == dict(added=1, lost=1, extra=-30500, removed=49500, net=-80000, ex3=-80000)


def test_before_access_and_percent_of_current_cash():
    rows = [(ENTRY, offer(ENTRY, 120000, [-10000])), (ENTRY + 5, offer(ENTRY + 5, 150000, [50000], skip=True))]
    for case in ("base", "stress"):
        x = run(rows, 1500, case)
        assert x.flow["budget"] == 1 and x.metric["trades"] == 1 and x.account.cash < START
        assert x.account.orders[0].cap == 150000
        assert x.metric["net"] == (-10500 if case == "base" else -11002)
    first = run(rows, 1000)
    assert first.flow["budget"] == 2 and first.metric["trades"] == 0
