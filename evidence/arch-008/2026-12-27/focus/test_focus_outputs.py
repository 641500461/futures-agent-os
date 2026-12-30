from collections import Counter
import csv
from decimal import Decimal

from focus_rules import HERE, YEARS, PRODUCTS, read
from focus_report import pack, FOCUS
from verify_focus import CHECKS


def records(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames)
        for row in reader:
            assert None not in row and None not in row.values(), name
            yield row


def test_every_export_has_unique_headers_and_stable_line_counts():
    checks = read(HERE / "exports.json")
    checks.update(
        {
            "availability": 76,
            "coverage": 3,
            "deliveries": 576,
            "omit-entry": 948,
            "omit-group": 40,
            "shared-detail": 108,
            "shared": 198,
            "overlap": 72,
            "budget": 210,
            "budget-changes": 2390,
            "timing-effects": 3838,
            "timing": 72,
            "whole-trade": 120,
        }
    )
    assert {p.stem for p in HERE.glob("*.csv")} == set(checks)
    assert len(checks) == 29 and sum(checks.values()) == 39199
    for name, n in checks.items():
        assert sum(1 for _ in records(name)) == n, name


def test_missing_date_reconciles_replacements_and_annual_totals_after_delivery_exclusion():
    for r in records("omit-entry"):
        delta = Decimal(r["净变化元"])
        assert Decimal(r["重算净额元"]) - Decimal(r["原净额元"]) == delta
        assert Decimal(r["后续变化元"]) - Decimal(r["原交易净额元"]) == delta
        assert Decimal(r["新增净额元"]) - Decimal(r["消失原净额元"]) == delta
    for r in records("deliveries"):
        assert Decimal(r["重算净额元"]) == sum(Decimal(r[str(y) + "元"] or 0) for y in YEARS)
        if r["排除年"]:
            assert Decimal(r[r["排除年"] + "元"]) == 0


def test_every_clock_reconciles_by_trade_and_both_five_minute_references_agree():
    def key(r):
        return tuple(r[k] for k in ("预算", "成本", "K线分钟", "时点"))

    cash = Counter()
    for r in records("timing-effects"):
        delta = Decimal(r["净差元"])
        assert delta == Decimal(r["对照净额元"] or 0) - Decimal(r["原净额元"] or 0)
        if r["对照"] != "调整预算的变动项":
            cash[key(r)] += delta
    seen = {}
    for row in records("timing"):
        a, b, minutes, slot = key(row)
        base = (a, b)
        net = Decimal(row["净额元"])
        if minutes == "5":
            seen[base, slot] = net
        elif slot in ("10:30", "10:45"):
            assert row["参考日损益及状态一致"] == "1" and net == seen[base, slot]
        assert net == sum(Decimal(row[str(y) + "元"]) for y in YEARS)
        assert sum(int(row[k]) for k in ("成交", "超预算", "已占仓", "超价带", "无量")) == 90
        assert cash.pop(key(row)) == net - seen[base, "10:30"] == Decimal(row["总差额元"])
    assert len(seen) == 8 and not cash


def test_no_external_dependencies_and_aggregate_cap_equity_and_stress_are_reproducible():
    assert pack(["</script>"]) == '["\\u003c/script>"]'
    for p in PRODUCTS:
        d = read(HERE / "products" / (p + "-result.json"))
        assert d["promotion"] is False and d["mode"] == "pure_script" and d["focus"] == FOCUS[p]
        assert d["rolls"] == len(d["rollsList"])
        for r in d["accounts"].values():
            for period in ["metrics", "recent"] if r["key"] != "walk" else ["metrics"]:
                for mode, m in r[period].items():
                    initial = d["initial"]
                    cash = initial
                    peak = cash
                    dd = 0
                    for i, cap in m["fills"]:
                        trace = d["ledger"][str(i)]
                        rate = r["tier"]
                        if rate is None:
                            rate = int(d["choices"][d["dates"][i][:4]]["picked"].split("-")[1])
                        assert trace["risk"] <= cap == min(initial, cash) * rate // 1_000_000
                        s, t, u, v = trace["costs"][mode]
                        assert u == v == d["cost"]["mult"] * d["cost"]["tick"] * 100 * (2 if mode == "stress" else 1)
                        for j, q in enumerate(trace["trace"]):
                            mark = cash + q[-1] - s - u
                            if j == len(trace["trace"]) - 1:
                                mark -= t + v
                            peak = max(peak, mark)
                            dd = max(dd, peak - mark)
                        cash = mark
                    assert cash == initial + m["net"] and dd == m["dd"]


def test_verifier_has_no_network_or_write_subcommand():
    assert len(CHECKS) == 18
    for script, *args in CHECKS:
        assert (HERE / ("focus_" + script + ".py")).is_file()
        assert not args or (script == "walk" and len(args) == 1 and int(args[0]) in YEARS[2:])


def test_identical_daily_results_never_reduce_the_original_family():
    from focus_overlap import overlap
    from fractions import Fraction

    assert overlap(set(), set()) is None
    assert overlap({1, 3, 4}, {2, 3, 4}) == Fraction(1, 2)
    curves = read(HERE / "overlap.json")
    assert sum(r["total"] for r in curves.values()) == 129
    assert sum(r["active_pairs"] for r in curves.values()) == 70
    for p, v in curves.items():
        m = read(HERE / "products" / (p + "-result.json"))
        members = [t for r in v["curves"] for t in r["members"]]
        assert len(members) == len(set(members)) == 43 and set(members) == set(m["accounts"])
        for r in v["curves"]:
            assert all(
                m["accounts"][name]["metrics"][c]["net"] == r[c] for c in ("base", "stress") for name in r["members"]
            )


def test_adjacent_budget_differences_match_yearly_pnl_and_opposite_account_states():
    def group(r):
        return tuple(r[k] for k in ("品种", "编号", "低档", "高档", "成本"))

    fees = Counter()
    events = Counter()
    for change in records("budget-changes"):
        key = group(change)
        y = change["交易日"][:4]
        fees[key, y] += Decimal(change["增量元"])
        events[key, change["类别"]] += 1
    by_year = {(r["品种"], r["账户"], r["成本"], r["年份"]): Decimal(r["净额元"]) for r in records("annual")}
    for r in records("budget"):
        key = group(r)
        name, code, lo, hi, case = key

        def label(s):
            return code + "-" + str(int(Decimal(s[:-1]) * 10000))

        for kind in ("新增", "挤掉"):
            assert events.pop((key, kind), 0) == int(r[kind])
        delta = 0
        for y in map(str, YEARS):
            old = by_year[name, label(lo), case, y]
            new = by_year[name, label(hi), case, y]
            assert new - old == fees.pop((key, y), 0) == Decimal(r[y + "增量元"])
            delta += new - old
        assert delta == Decimal(r["净增量元"]) == Decimal(r["新增净额元"]) - Decimal(r["挤掉原净额元"])
        assert int(r["高档笔数"]) - int(r["低档笔数"]) == int(r["新增"]) - int(r["挤掉"])
    assert not fees and not events
