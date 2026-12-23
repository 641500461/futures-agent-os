from collections import defaultdict
import pytest
from capital_study import account, proposal_risk, periods
from swing_book import Frame, summary, operate
from swing_paths import Result
from swing_base import START, dates, PRODUCTS, lots, read, HERE
from swing_tape import read_product
from verify_swing import cents, table

P = "DCE.pp"
C = "DCE.c"
KEY = "band"


def cases(fail=False):
    labels = dates()[0][100:104]
    lookup = {p: {} for p in PRODUCTS}
    choices = {p: {2021: KEY} for p in PRODUCTS}
    for p, budget in [(P, 96000), (C, 30000)]:
        for i, d in enumerate(labels):
            first = 1000 + 1440 * i
            data = Result(
                "stop", first, first + 1450, 100, 100, 100, 100, 500, 500, 500000, -5000, 0, 0, 0, 0, 4, [0, -5000]
            )
            record = "band" if p == P and fail else list(data)
            f = Frame(
                d, 2021, lots(p, d)[0], {KEY: 1} if i < 3 else {}, {"short": [budget, 500000]}, {"s+base": record}, True
            )
            lookup[p][d] = f
    return lookup, labels, choices


@pytest.mark.parametrize("mode,first", [("project", P), ("lower", C)])
def test_shared_respects_budget_and_first_position(mode, first):
    current, days, schedules = cases()
    b, counts = account(current, days, schedules, mode, "base")
    assert counts == dict(signals=6, trades=2, same_date=2, occupied=2)
    assert all(r.month.startswith(first) for r in b.orders)
    assert b.cash == START - 12400 and len(b.orders) == 2 and summary(b)["net"] == -12400
    b, counts = account(*cases(True), mode, "base")
    assert all(r.month.startswith(C) for r in b.orders) and counts.get("band", 0) == (2 if mode == "project" else 0)
    current[P][days[0]].checks["short"][0] = 100001
    b, counts = account(current, days, schedules, "project", "base")
    assert counts["budget"] == 1 and b.orders[0].month.startswith(C)


def test_exposure_and_static_tariff_decompose():
    frames = read_product(P)
    risk = proposal_risk(P, frames)
    assert risk["signals"] >= risk["within"] >= risk["dates_within"]
    ledger = operate(P, frames, KEY, "budget")
    for y in (2021, 2025):
        stats = periods(ledger, y)
        assert stats["trades"] == sum(ledger.days[r.begin][:4] >= str(y) for r in ledger.orders)
        assert stats["net"] == stats["long"] + stats["short"] == stats["ticks"][0]
        assert stats["ticks"][-1] == stats["net"] - 5 * stats["slip"]


def test_single_account_all_base_receipts_reconcile():
    from capital_study import ORDERS, OUTPUT
    from swing_labels import label

    books = read(OUTPUT)["shared"]
    cash = defaultdict(lambda: START)
    last = {}
    ticket = defaultdict(int)
    for r in table("single-trades"):
        k = r["方法"], r["顺序"]
        assert cash[k] == cents(r["开仓前权益元"])
        assert r["开仓交易日"] > last.get(k, "") and r["开仓时间"] <= r["平仓时间"]
        assert cents(r["事前风险元"]) <= cents(r["上限元"]) == min(100000, cash[k] // 1000)
        assert cents(r["毛额元"]) - cents(r["手续费元"]) - cents(r["滑点元"]) == cents(r["净额元"])
        cash[k] += cents(r["净额元"])
        assert cash[k] == cents(r["退出后权益元"])
        ticket[k] += 1
        last[k] = r["平仓交易日"]
    for method, methods in books.items():
        for key, cases in methods.items():
            book = cases["base"]
            k = label(method), ORDERS[key]
            assert book["net"] == cash[k] - START and ticket[k] == book["trades"]
    assert not read(HERE / "capital-study.json")["promotion"]
