"""Independent checks against the earlier CSVs and cash ledgers, without recalibrating the score."""

from collections import Counter, defaultdict
from decimal import Decimal as D
from fractions import Fraction as F
from statistics import median

import pytest

from shortlist import ARCHIVE, COMMON, PRODUCTS, ROOT, YEARS, rows
from shortlist_controls import distribution
from shortlist_history import frozen, train
from shortlist_overlap import retained


def table(key):
    return list(rows(ROOT / (key + ".csv")))


def test_prior_annual_files_and_future_are_separate(monkeypatch):
    import shortlist_history as mod

    original = mod.history
    cutoff = []

    def past_only(year):
        cutoff.append(year)
        data = original(year)
        assert all(int(v["day"][:4]) < year for v in data)
        return data

    monkeypatch.setattr(mod, "history", past_only)
    for y in YEARS[2:]:
        assert train(y) == frozen(y)
    assert cutoff == list(YEARS[2:])


def test_actual_data_score_from_independent_csv():
    # Recompute without using grade, average, rank, or the evaluation JSON.
    annual = defaultdict(dict)
    delayed = {}
    cases = {}
    for row in rows(ARCHIVE / "annual.csv"):
        annual[row["代码"], row["账户"], row["成本"]][int(row["年份"])] = (D(row["净额元"]), int(row["成交"]))
    for row in rows(ARCHIVE / "cases.csv"):
        title = {"基础成本": "基础", "费用滑点加压": "加压"}.get(row["情景"])
        if title:
            cases[row["代码"], row["账户"], title] = row
        if row["情景"] == "延后并加压":
            delayed[row["代码"], row["账户"]] = D(row["净额元"])
    scores = Counter()
    tested = Counter()
    for q in rows(ARCHIVE / "summary.csv"):
        p, tag = q["代码"], q["账户"]
        k = tag.split("-")[0]
        if k not in COMMON or not tag.endswith("-5000"):
            continue
        tested[p] += 1
        if min(D(q["净额元"]), D(q["加压后元"])) <= 0:
            continue
        scores[p] += F(0)
        weights = [F(1)]
        valid_years = set(YEARS)
        recent = risk = drawdown = True
        for title in ("基础", "加压"):
            series = annual[p, tag, title]
            counts = [series[y][1] for y in YEARS]
            weights.extend((F(sum(counts), 30), F(sum(counts[-2:]), 10), F(sum(min(n, 2) for n in counts), 12)))
            valid_years &= {y for y, (amount, n) in series.items() if amount > 0}
            recent &= series[2025][0] + series[2026][0] > 0
            row = cases[p, tag, title]
            drawdown &= D(row["净额元"]) > D(row["日末回撤元"])
            risk &= row["亏损超限"] == "0"
        ex3 = min(D(q["去三笔元"]), D(q["加压去三笔元"])) > 0
        count = 1 + sum((recent, len(valid_years) >= 4, ex3, drawdown, delayed[p, tag] > 0, risk))
        scores[p] += F(count * 100, 7 * {"B": 9, "T": 6, "L": 3}[k[0]]) * min(weights)
    assert tested == {p: 6 for p in PRODUCTS}
    actual = table("screen")
    assert [q["代码"] for q in actual] == sorted(PRODUCTS, key=lambda p: (-scores[p], p))
    assert [q["研究分"] for q in actual] == [f"{float(scores[q['代码']]):.4f}" for q in actual]
    assert [q["品种"] for q in actual if int(q["重点研究"])] == ["沪铜", "聚丙烯", "生猪", "棉花", "豆油"]


def test_top_three_and_best_year_not_ordered():
    trades = [("2021", D(500)), ("2021", D(-400)), ("2022", D(50)), ("2023", D(50)), ("2024", D(50))]
    assert retained(trades) == ("2021", 0, 0)
    assert sum(v for y, v in trades) - 600 < 0


def test_benchmark_ties():
    q = distribution([150] * 252, 150)
    assert (q["高于中位"], q["相同组数"], q["名次"]) == (0, 252, 1)
    with pytest.raises(ValueError, match="MISSING_COMBINATION"):
        distribution([1] * 251, 1)


def test_all_annual_scopes():
    leaders = table("annual-leaders")
    pooled = table("annual-pools")
    controls = table("annual-benchmark")
    assert (len(leaders), len(pooled), len(controls)) == (40, 192, 48)
    for y in YEARS[2:]:
        annual = [r for r in leaders if int(r["年份"]) == y]
        assert {r["代码"] for r in annual if int(r["当年入选五种"])} == set(frozen(y)["selected"])
        assert len(annual) == 10 and all(int(r["训练截至"][:4]) == y - 1 for r in annual)
    for q in controls:
        assert sum(int(q[k]) for k in ("更高组数", "相同组数", "更低组数")) == 252
        assert int(q["名次"]) == 1 + int(q["更高组数"])
        assert int(q["高于中位"]) == int(D(q["入选净额元"]) > D(q["同规模中位元"]))
    for q in (r for r in table("comparison") if r["规则"] == "全部"):
        group = [r for r in controls if r["成本"] == q["成本"]]
        assert len(group) == 24
        assert sum(int(r["高于中位"]) for r in group) == int(q["超过252组合中位次数"])
        assert median(D(r["入选净额元"]) for r in group) == D(q["入选五种单组净额中位元"])
        assert sum(D(r["入选净额元"]) > 0 for r in group) == int(q["入选五种盈利次数"])


def test_all_ledgers_match_fees_and_slippage():
    for q in table("focus-costs") + table("fixed-pools") + table("annual-pools"):
        assert D(q["净额元"]) == D(q["毛额元"]) - D(q["滑点元"]) - D(q["手续费元"])


def test_two_distinct_t1_per_product():
    records = table("focus-costs")
    identities = {(r["代码"], r["来源"], r["账户"], r["成本"]) for r in records}
    assert len(identities) == len(records) == 594
    for p in {r["代码"] for r in records}:
        assert {r["来源"] for r in records if r["代码"] == p and r["账户"] == "T1-5000"} == {"本轮规则", "期限结构"}


def test_focus_summary_from_scenario_intersections():
    by_id = defaultdict(dict)
    for r in table("focus-costs"):
        by_id[r["代码"], r["来源"], r["账户"]][r["成本"]] = r
    assert len(by_id) == 198
    total = Counter()
    for group in table("focus-summary"):
        records = [s for (p, kind, tag), s in by_id.items() if p == group["代码"]]
        assert len(records) == int(group["固定账户"])
        for field, expected in (
            ("净额元", "两档均正"),
            ("去最大三笔元", "两档各去三笔均正"),
            ("先去年再去三笔元", "两档先去最好年再去三笔均正"),
        ):
            n = sum(min(D(d[c][field]) for c in ("基础", "加压")) > 0 for d in records)
            assert n == int(group[expected])
            total[field] += n
    assert list(total.values()) == [89, 18, 3]


def test_supplemental_controls_are_balanced():
    controls = table("cross-checks")
    assert Counter(r["代码"] for r in controls) == {p: 28 for p in PRODUCTS}
    assert not any(int(q["原扩大校正通过"]) for q in controls)
    assert not any(int(q["完整通过"]) for q in table("rules"))
    assert sum(int(q["计入初筛"]) for q in table("rules")) == 60


def test_pp_overlap_and_cost():
    data = table("pp-overlap")
    assert len(data) == 6
    matched = [r for r in data if r["乙"] == "B2-5000"]
    assert len(matched) == 2 and all(r["完全相同笔数"] == "74" and r["乙笔数"] == "75" for r in matched)
    for r in table("pp-cost-room"):
        assert r["原加压最好年"] == r["再扣后最好年"] == "2026"
        assert D(r["原剔除后元"]) - D(r["原剔除后笔数"]) * 10 == D(r["再扣且剔除后元"])


def test_copper_gap_losses_across_six_rules():
    tags = {k + "-5000" for k in COMMON}
    cu = [
        v
        for v in rows(ARCHIVE / "trades.csv")
        if v["代码"] == "SHFE.cu" and v["账户"] in tags and v["成本"] == "加压" and -D(v["净额元"]) > D(v["预算元"])
    ]
    assert {r["账户"] for r in cu} == tags and len(cu) == 12
    assert all(r["跳空"] == r["超限"] == "1" and D(r["计划风险元"]) <= D(r["预算元"]) for r in cu)
    assert len({(r["合约"], r["出场时间"]) for r in cu}) == 10
    assert min(D(r["净额元"]) for r in cu) == D("-9018.02")
