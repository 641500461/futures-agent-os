from collections import Counter, defaultdict
import csv
from decimal import Decimal
from focus_tables import HERE, SCHEMA, read


def records(key):
    with (HERE / (key + ".csv")).open("r", encoding="utf-8-sig") as f:
        data = csv.DictReader(f)
        assert data.fieldnames == SCHEMA[key].split()
        for r in data:
            assert None not in r and None not in r.values()
            yield r


def test_csv_totals_and_schema_include_idle_and_unprofitable_variants():
    counts = read(HERE / "exports.json")
    assert set(counts) == set(SCHEMA)
    for k in counts:
        assert sum(1 for _ in records(k)) == counts[k]
    assert counts["summary"] == 129 and counts["pairs"] == 132 and counts["triggers"] == 3 * 1446


def test_reconcile_every_trade_and_annual_return_equal_to_the_cash_change():
    amounts = Counter()
    count = Counter()
    end = defaultdict(lambda: Decimal(1000000))
    for r in records("trades"):
        tag = (r["品种"], r["账户"], r["成本"])
        y = r["入场交易日"][:4]
        assert y == r["出场交易日"][:4]
        net = Decimal(r["净额元"])
        assert Decimal(r["毛额元"]) - Decimal(r["手续费元"]) - Decimal(r["滑点元"]) == net
        assert end[tag] == Decimal(r["入场权益元"])
        end[tag] += net
        assert end[tag] == Decimal(r["出场权益元"])
        amounts[tag, y] += net
        count[tag, y] += 1
    for r in records("annual"):
        tag = (r["品种"], r["账户"], r["成本"])
        y = r["年份"]
        assert count.pop((tag, y), 0) == int(r["成交"])
        assert amounts.pop((tag, y), 0) == Decimal(r["净额元"]) == Decimal(r["上半年元"]) + Decimal(r["下半年元"])
    assert not amounts and not count
    for r in records("summary"):
        assert int(r["信号"]) == sum(int(r[k]) for k in ("占仓拦截", "预算拦截", "资金拦截", "超价带", "无量", "成交"))
        for c, k in (("基础", "净额元"), ("加压", "加压后元")):
            assert end[r["品种"], r["账户"], c] - 1000000 == Decimal(r[k])
