"""Cross-foot the final tables by named keys. CSV readers cannot rely on row order."""

from collections import Counter
from swing_base import PRODUCTS, YEARS, NAMES, read
from swing_labels import MODE
from structure_book import OUTCOME, RULES
from verify_swing import table, cents
from five_check import REVIEW


def key(row):
    return row["代码"], row["标识"], row["情景"]


def test_fine_execution_uses_every_candidate_and_the_same_frozen_comparison():
    def index(row):
        return *key(row), row["口径"]

    f = read(REVIEW)
    old = {index(v): v for v in table("scenarios")}
    fine = {index(v): v for v in table("five")}
    assert len(fine) == len(old) == 2880 and old.keys() == fine.keys()
    for k, r in fine.items():
        o = old[k]
        assert [r["15分钟" + v] for v in ("笔数", "净额元", "跳空", "双触", "薄量", "超限")] == [
            o[j] for j in ("笔数", "净额元", "跳空止损", "同根双触", "薄量", "实际超限")
        ]
        assert cents(r["5分钟净额元"]) - cents(r["15分钟净额元"]) == cents(r["差异元"])
    for q, name in MODE.items():
        selected = [r for r in fine.values() if r["口径"] == name and r["情景"] == "主情景"]
        assert len(selected) == f["comparison"][q]["compared"] == 160
        assert sum(cents(r["差异元"]) != 0 for r in selected) == f["comparison"][q]["changed_cash"]
        assert (
            sum((cents(r["15分钟净额元"]) > 0) != (cents(r["5分钟净额元"]) > 0) for r in selected)
            == f["comparison"][q]["changed_sign"]
        )
        for r in selected:
            z = f["results"][q][r["代码"]][r["标识"]]
            assert cents(r["5分钟净额元"]) == z["net"] == sum(z["annual"].values())


def test_all_sixty_pairs_cover_primary_and_follow_up_including_inactive_days():
    data = table("coverage")
    assert len(data) == 60
    assert {(r["代码"], int(r["年份"])) for r in data} == {(p, y) for p in PRODUCTS for y in YEARS}
    for r in data:
        assert "2021-01-04" <= r["交易首日"] <= r["可计算首日"] <= r["交易末日"] <= "2026-12-21"
        assert r["品种"] == NAMES[r["代码"]]
        assert int(r["5分钟根数"]) == 3 * int(r["15分钟根数"])
        assert int(r["仅预热"]) == (62 if r["年份"] == "2021" else 0)
        assert int(r["方向信号"]) >= int(r["预算拦截"]) + int(r["预算内完成交易"])
        assert int(r["追加规则信号"]) >= int(r["追加信号符合硬上限"]) >= int(r["追加规则成交"])
    for name, expected in {
        "交易日": 14455,
        "换月日数": 275,
        "5分钟根数": 1046967,
        "15分钟根数": 348989,
        "复核路径": 122913,
        "方向信号": 19938,
        "预算内完成交易": 2302,
    }.items():
        assert sum(int(r[name]) for r in data) == expected
    c = read(REVIEW)["counts"]
    for measure, field in [
        ("5分钟无量根数", "zero_volume"),
        ("成交盈亏变化路径", "changed_cash"),
        ("保证金峰值变化路径", "changed_margin"),
    ]:
        assert sum(int(r[measure]) for r in data) == c[field]


def test_duration_crosses_all_actual_instrument_and_cost_keys():
    primary = table("scenarios")
    expected = {key(v): v for v in primary if v["口径"] == MODE["budget"]}
    expected.update({key(r): r for r in table("structure-cases")})
    rows = table("duration")
    assert len(rows) == len({key(r) for r in rows}) == 760
    for r in rows:
        detail = expected[key(r)]
        assert r["完成笔数"] == detail["笔数"]
        assert (
            cents(r["开仓日净变动元"]) + cents(r["开仓日以后净变动元"]) == cents(r["净额元"]) == cents(detail["净额元"])
        )
        assert (
            int(r["滚动十二个月区间数"])
            == sum(int(r[k]) for k in ("正区间", "负区间", "平区间"))
            == {"stage": 24, "own": 36, "external": 36}.get(r["标识"], 56)
        )
        assert int(r["最长低于前高交易日数"]) >= int(r["期末仍低于前高交易日数"])
        if int(r["负区间"]):
            assert cents(r["最弱区间净额元"]) < 0
        if int(r["跨日笔数"]) == 0:
            assert cents(r["开仓日以后净变动元"]) == int(r["合计跨交易日数"]) == 0


def test_matched_holding_differences_belong_to_the_same_opening_population():
    report = read(OUTCOME)
    ev = report["results"]
    agg = Counter()
    for row in table("structure"):
        p, k = row["代码"], row["标识"]
        entry = ev[p][k]
        assert row["规则"] == RULES[k]
        assert int(row["所有信号"]) == sum(
            int(row[j]) for j in ("已持仓或当日退出", "超预算", "资金不足", "跳离区间", "无成交量", "完成笔数")
        )
        assert (
            cents(row["相同开仓日内元"]) + cents(row["相同开仓隔夜增量元"])
            == cents(row["净额元"])
            == cents(row["入场日净额元"]) + cents(row["后续日净额元"])
        )
        assert cents(row["独立日内元"]) == entry["metrics"]["flat"]["net"]
        assert entry["metrics"]["flat"]["overnights"] == 0
        assert int(row["跨日笔数"]) == entry["paired"].get("crossed", 0)
        assert 0 <= int(row["跨日笔数"]) <= int(row["完成笔数"])
        agg.update(
            tickets=int(row["完成笔数"]),
            signals=int(row["所有信号"]),
            multi_day=int(row["跨日笔数"]),
            breaches=int(row["实际亏损超限"]),
            profitable=int(cents(row["净额元"]) > 0),
            overnight_improved=int(cents(row["相同开仓隔夜增量元"]) > 0),
        )
    assert all(report["total"][k] == v for k, v in agg.items())
    assert not report["eligible"]


def test_no_affordable_setup_is_an_observed_zero_instead_of_a_missing_year():
    from structure_book import SOURCE
    from audit_coverage import structure_counts

    year = read(SOURCE)["years"]["2021"]
    raw = year["coverage"]["DCE.lh"]
    assert "within" not in raw
    assert structure_counts(year, "DCE.lh")["within"] == 0
    assert min(x[3] for r in year["receipts"]["DCE.lh"] for x in r[3]) > 100000
    (record,) = [v for v in table("coverage") if v["年份"] == "2021" and v["代码"] == "DCE.lh"]
    assert [record[k] for k in ["追加规则信号", "追加信号符合硬上限", "追加规则成交"]] == ["55", "0", "0"]


def test_portable_report_matches_every_dated_fill_and_the_cost_attrition_table():
    """Re-read the delivered HTML without calling its builder or its JavaScript."""
    from base64 import b64decode
    from collections import defaultdict
    import gzip
    import json
    import re
    from swing_base import HERE
    from test_swing_reporting import sections

    payload = (HERE / "report.html").read_text()
    encoded = re.search(r'id="data">([^<]+)', payload).group(1)
    data = json.loads(gzip.decompress(b64decode(encoded, validate=True)))
    rolls = {(r["代码"], r["标识"], r["情景"]): r for r in table("duration")}
    trades = defaultdict(list)
    for source in ("trades", "structure-trades"):
        for row in table(source):
            trades[row["代码"], row.get("口径", MODE["budget"]), row["标识"]].append(row)
    figures = [Counter(), Counter()]
    views = tickets = periods = 0
    for p, product in data["products"].items():
        for scope, account in product["accounts"].items():
            for key, b in account["rows"].items():
                views += 1
                receipts = trades[p, MODE[scope], key]
                dates = [d for d in data["calendar"] if b["first"] <= d <= b["last"]]
                assert len(receipts) == b["trades"]
                for r, t in zip(receipts, b["path"]["orders"], strict=True):
                    tickets += 1
                    assert (dates[t[0]], dates[t[1]], t[3], t[4], t[5], t[9]) == (
                        r["开仓交易日"],
                        r["平仓交易日"],
                        r["合约"],
                        r["开仓时刻"],
                        r["平仓时刻"],
                        cents(r["净额元"]),
                    )
                if scope != "budget":
                    continue
                if key not in ("own", "stage", "external", "consensus"):
                    figures[int(b["local"])].update(
                        total=1,
                        active=int(bool(receipts)),
                        gross=int(b["gross"] > 0),
                        net=int(b["net"] > 0),
                        stress=int(min(b["net"], b["compare"]["stress"][0]) > 0),
                        ex3=int(b["ex3"] > 0),
                        passed=int(b["passed"]),
                    )
                for tag, series in b["path"].items():
                    if tag == "orders":
                        continue
                    periods += 1
                    recorded = rolls[p, key, data["conditions"][tag]]
                    monthly = Counter()
                    for d, v in zip(dates, series, strict=True):
                        m = int(d[:4]) * 12 + int(d[5:7]) - 1
                        if 2021 * 12 + 4 <= m < 2026 * 12 + 11:
                            monthly[m] += v
                    results = [sum(monthly[i + j] for j in range(12)) for i in range(min(monthly), max(monthly) - 10)]
                    assert len(results) == int(recorded["滚动十二个月区间数"])
                    assert min(results) == cents(recorded["最弱区间净额元"])
                    assert sum(x > 0 for x in results) == int(recorded["正区间"])
    assert (views, tickets, periods) == (350, 12913, 760)
    groups = next(x["规则组"] for x in sections() if "规则组" in x)
    for row, counts in zip(groups, [*figures, figures[0] + figures[1]], strict=True):
        assert list(map(int, row[1:])) == [
            counts[k] for k in ("total", "active", "gross", "net", "stress", "ex3", "passed")
        ]
