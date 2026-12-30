"""Independently check the decimal receipts users open. Do not import the simulator."""

import csv
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCENARIOS = {"基础成本": "基础", "费用滑点加压": "加压"}


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def reconcile(total, receipts):
    starting = balance = Decimal(1_000_000)
    last = ""
    fee = slip = net = Decimal(0)
    breaches = 0
    years = defaultdict(Decimal)
    wins = []
    for e in receipts:
        assert Decimal(e.get("入场权益元", e.get("权益元"))) == balance
        cap = Decimal(e["预算元"])
        assert 0 < Decimal(e["计划风险元"]) <= cap <= Decimal(10_000)
        assert last < e["入场交易日"] <= e["出场交易日"]
        last = e["出场交易日"]
        assert "2021-01-04" <= e["入场交易日"] and last <= "2026-12-21" and last[:4] == e["入场交易日"][:4]
        value, charge, impact = (Decimal(e[k]) for k in ("净额元", "手续费元", "滑点元"))
        assert min(charge, impact) > 0
        fee += charge
        slip += impact
        net += value
        balance += value
        breaches += int(-value > cap)
        years[last[:4]] += value
        if value > 0:
            wins.append(value)
        if "毛额元" in e:
            assert Decimal(e["毛额元"]) == value + charge + impact
            assert Decimal(e["出场权益元"]) == balance
    assert net == balance - starting == Decimal(total["净额元"])
    assert Decimal(total["手续费元"]) == fee and Decimal(total["滑点元"]) == slip
    assert net + fee + slip == Decimal(total["毛额元"])
    assert breaches == int(total["亏损超限"]) and len(receipts) == int(total["成交"])
    assert sum(years.values()) == net
    assert Decimal(total["去三笔元"]) == net - sum(sorted(wins, reverse=True)[:3])
    for y in range(2021, 2027):
        if str(y) + "年元" in total:
            assert Decimal(total[str(y) + "年元"] or 0) == years[str(y)]
    return years


@pytest.mark.parametrize(
    ("file", "detail", "columns", "expected"),
    [
        ("cases", "trades", "品种 账户", 226),
        ("shared", "shared-trades", "规则 排序 范围", 72),
        ("watchlist", "watchlist-trades", "方法 排序 范围", 36),
    ],
)
def test_all_exported_single_slot_ledgers(file, detail, columns, expected):
    def key(r):
        return (*(r[c] for c in columns.split()), r.get("成本", SCENARIOS.get(r.get("情景"))))

    ledger = defaultdict(list)
    for e in rows(detail):
        ledger[key(e)].append(e)
    annual = defaultdict(dict)
    if file == "cases":
        for r in rows("annual"):
            assert Decimal(r["净额元"]) == Decimal(r["上半年元"]) + Decimal(r["下半年元"])
            assert r["年份"] not in annual[key(r)]
            annual[key(r)][r["年份"]] = Decimal(r["净额元"])
    seen = set()
    for r in rows(file):
        k = key(r)
        if k[-1] not in SCENARIOS.values():
            continue
        assert k not in seen
        seen.add(k)
        years = reconcile(r, ledger.pop(k, []))
        if file == "cases":
            amounts = annual.pop(k)
            assert set(years) <= set(amounts)
            assert all(years[y] == v for y, v in amounts.items())
    assert len(seen) == expected and not ledger and not annual


def test_reject_inconsistent_trade_receipt():
    z = rows("trades")[0]
    m = dict(z)
    m["出场权益元"] = str(Decimal(z["出场权益元"]) + Decimal("0.01"))
    with pytest.raises(AssertionError):
        reconcile({}, [m])
