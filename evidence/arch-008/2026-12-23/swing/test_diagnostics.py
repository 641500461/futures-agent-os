from collections import Counter
from swing_base import HERE, PRODUCTS, read
from swing_labels import MODE
from swing_rules import POOLS
from swing_tape import read_product
from verify_swing import cents, table
from signal_trace import filters


def test_every_trade_in_the_signal_export_has_one_budgeted_ticket():
    proposals = table("proposals")
    rows = table("trades")
    expected = Counter(
        (r["代码"], r["标识"], r["开仓交易日"], r["开仓时刻"], r["平仓时刻"], r["净额元"])
        for r in rows
        if r["口径"] == MODE["budget"] and r["标识"] in POOLS[r["代码"]]
    )
    actual = Counter()
    ids = set()
    for r in proposals:
        k = (r["代码"], r["标识"], r["交易日"])
        assert k not in ids
        ids.add(k)
        if r["结果"] == "成交":
            assert cents(r["事前风险元"]) <= cents(r["当时上限元"])
            actual[*k, r["开仓时刻"], r["平仓时刻"], r["净额元"]] += 1
        else:
            assert not (r["净额元"] or r["平仓时刻"] or r["开仓时刻"])
        if r["结果"] == "超预算":
            assert cents(r["事前风险元"]) > cents(r["当时上限元"])
    assert len(ids) == read(HERE / "scope.json")["projections"]["total"]["votes"]
    assert actual == expected
    groups = Counter(r["代码"] for r in proposals)
    assert groups == {p: sum(len(r.side) for r in read_product(p)) for p in PRODUCTS}


def test_explained_steps_and_last_half_are_consistent():
    f = dict(channel=-0.8, rsi=-0.7, eff=0.12, q15=0.01)
    assert filters(f, "band") == (True, True, True, True)
    assert filters(dict(f, q15=0), "band") == (True, True, True, False)
    assert filters(dict(f, eff=0.32), "band") == (False, False, False, False)
    assert filters(dict(retake=-1, loc=-0.7, hour=0.3), "retake") == (True, True, False, False)
    for r in table("focus-activity"):
        line = [int(r[k]) for k in ("总日数", "特征可用", "条件一", "条件二", "条件三", "方向信号", "成交")]
        assert line == sorted(line, reverse=True)


def test_wider_multiplicity_never_makes_a_finding_stronger():
    adjust = table("correction")
    assert adjust
    for row in adjust:
        assert cents(row["330项同时下界元"]) <= cents(row["300项同时下界元"]) <= cents(row["单项下界元"])
