"""Cross-foot the human readout against the sealed result and the actual number of opportunities."""

from collections import Counter
from decimal import Decimal
from swing_base import HERE, PRODUCTS, SCOPES, NAMES, read
from swing_rules import POOLS
from swing_eval import EVALUATION
from swing_tape import read_product
from swing_labels import MODE, label
from verify_swing import cents, table
from capital_study import OUTPUT


def number(value):
    value = value.replace("**", "").replace(",", "").replace("−", "-").replace("%", "")
    return Decimal(value)


def sections():
    blocks = []
    current = None
    for line in (HERE / "findings.md").read_text().splitlines():
        if not line.startswith("|"):
            current = None
        elif not line.startswith("|---"):
            fields = line[1:-1].split("|")
            if current is None:
                current = {fields[0]: []}
                blocks.append(current)
            else:
                next(iter(current.values())).append(fields)
    return blocks


def test_annual_headlines_and_accounting_costs():
    results = read(EVALUATION)["results"]["budget"]
    lines = sections()
    rows = next(x["年份"] for x in lines if "年份" in x)
    assert len(rows) == 6
    for row in rows:
        y = row[0][:4]
        for pos, (p, k) in enumerate((("DCE.pp", "band"), ("DCE.c", "retake"))):
            cash = results[p]["trials"][k]["metrics"]
            assert list(map(number, row[3 * pos + 1 : 3 * pos + 4])) == [
                cash["base"]["counts"][y],
                Decimal(cash["base"]["annual"][y]) / 100,
                Decimal(cash["stress"]["annual"][y]) / 100,
            ]
    focus = next(x["预算内固定规则"] for x in lines if "预算内固定规则" in x)
    cols = {r[0]: r[1:] for r in focus}
    for j, (p, k) in enumerate((("DCE.pp", "band"), ("DCE.c", "retake"))):
        tables = results[p]["trials"][k]["metrics"]
        a = tables["base"]
        assert [number(t) * 100 for t in cols["手续费 / 滑点"][j].split(" / ")] == [a["fee"], a["slip"]]
        assert number(cols["毛额"][j]) * 100 == a["gross"]
        assert number(cols["日末最大回撤"][j]) * 100 == a["dd"]
        assert number(cols["去前三笔盈利"][j]) * 100 == a["ex3"]
        for key, case in [("成本加压", "stress"), ("推迟并加压", "combined"), ("反向对照", "reverse")]:
            assert number(cols[key][j]) * 100 == tables[case]["net"]
        assert number(cols["**净额 / 收益率**"][j].split(" / ")[0]) * 100 == a["net"]


def test_coverage_explanations_and_shared_account():
    flow = Counter((r["品种"], r["结果"]) for r in table("proposals"))
    risks = read(OUTPUT)["risks"]
    lines = sections()
    rows = next(x["品种"] for x in lines if "品种" in x and len(x["品种"]) == 10)
    for p, r in zip(PRODUCTS, rows, strict=True):
        assert NAMES[p] in r[0] and p + ".html" in r[0]
        assert number(r[1]) == risks[p]["signals"]
        assert number(r[-1]) * 100 == risks[p]["minimum"]
        assert number(r[1]) == sum(map(number, r[2:-1]))
        assert list(map(number, r[2:-1])) == [
            flow[NAMES[p], v] for v in ("持仓中或当日退出", "超预算", "开盘价超区间", "成交")
        ]
    ledger = read(OUTPUT)["shared"]
    shared = next(x["共享账户的研究方法"] for x in lines if "共享账户的研究方法" in x)
    for k, row in zip(("own", "stage", "consensus", "external"), shared, strict=True):
        b = ledger[k]["project"]
        assert b["base"]["trades"] == number(row[2])
        assert [number(t) * 100 for t in row[3:]] == [b[c]["net"] for c in ("base", "stress", "delay", "combined")]


def test_primary_screen_is_not_a_selection_of_best_rows():
    ev = read(EVALUATION)
    allkeys = set()
    proposals = 0
    records = {p: read_product(p) for p in PRODUCTS}
    for p in PRODUCTS:
        proposals += sum(len(b.side) for b in records[p])
        for q in SCOPES:
            for k, x in ev["results"][q][p]["trials"].items():
                if "gate" not in x:
                    continue
                allkeys.add((p, q, k))
                m = x["metrics"]["base"]
                if not m["trades"] or m["net"] <= 0:
                    assert not x["bounds"] and not x["gate"]["strong"]
                if x["gate"]["pre"]:
                    assert all(v["net"] > 0 for c, v in x["metrics"].items() if c != "reverse")
                    assert m["net"] > x["metrics"]["reverse"]["net"]
                    assert m["ex3"] > 0 and min(m["annual"]["2025"], m["annual"]["2026"]) > 0
                    if q == "budget":
                        assert all(
                            not v["over_cap"] and not v["breach"] for c, v in x["metrics"].items() if c != "reverse"
                        )
    assert len(allkeys) == 300 and proposals == 19938
    for q in SCOPES:
        outcomes = [ev["results"][q][p]["trials"][k] for p in PRODUCTS for k in POOLS[p]]
        assert len(outcomes) == 120
        assert sum(x["gate"]["pre"] for x in outcomes) == ev["summary"][q]["fixed"]["pre"]
    assert not any(ev["results"][q][p]["trials"][k]["gate"]["strong"] for p, q, k in allkeys)


def test_received_decisions_use_only_earlier_years_and_do_not_repeat_later():
    for r in table("choices"):
        later = int(r["评估年"])
        origin = int(r["训练截止"])
        assert origin == (2023 if r["方法"] == label("stage") else later - 1)
        inputs = read(HERE / "selection" / f"{origin + 1}.json.gz")
        scope = next(q for q, t in MODE.items() if t == r["口径"])
        tags = inputs["choices"][scope][r["代码"]]
        rule = tags["external" if r["方法"] == label("external") else "own"]
        assert r["所选规则"] == label(rule)
        if not rule:
            assert int(r["笔数"]) == 0 and cents(r["净额元"]) == 0


def test_both_sides_use_the_delivered_trading_day_grid():
    from swing_base import grid, costs

    crossed = 0
    for r in table("trades"):
        p = r["代码"]
        v = costs(p)[0]
        a, b = r["开仓交易日"], r["平仓交易日"]
        assert (cents(r["开滑点元"]), cents(r["平滑点元"])) == (grid(p, a) * v.mult, grid(p, b) * v.mult)
        if p == "DCE.y" and a < "2026-04-10" <= b:
            assert (r["开滑点元"], r["平滑点元"]) == ("20.00", "10.00")
            crossed += 1
    assert crossed == 3


def test_frozen_time_diagnostics_match_the_narrative_including_the_negative_periods():
    from swing_duration import primary
    from swing_eval import get_studies

    results = read(EVALUATION)["results"]["budget"]
    frozen = get_studies()
    lookup = {}
    for p, key in (("DCE.pp", "band"), ("DCE.c", "retake")):
        for line in primary(p, results, frozen):
            if line[4] == key:
                lookup[f"{NAMES[p]} · {line[5]}"] = line
            if p == "DCE.c" and line[4] == "stage" and line[5] == "主情景":
                assert line[12:19] == [24, 23, 1, 0, "2024-06", "2025-05", "-7.20"]
    rows = next(x["原规则与情景"] for x in sections() if "原规则与情景" in x)
    assert len(rows) == 6
    for title, first, later, rate, low, count in rows:
        line = lookup[title]
        assert (number(first), number(later)) == (Decimal(line[9]), Decimal(line[10]))
        assert [int(t.strip()) for t in rate.split("/")] == [line[13], line[12]]
        assert (number(low), number(count)) == (Decimal(line[18]), line[19])


def test_two_profitable_other_rules_have_a_realized_budget_breach_inside_one_exchange_day():
    tickets = table("trades")
    sets = read(EVALUATION)["results"]["budget"]
    for p, rule, start, end, risk, loss, net in (
        ("SHFE.fu", "release", "2025-04-08", "2025-04-09", 62614, 154290, 664154),
        ("DCE.y", "peer", "2023-03-09", "2023-03-10", 99000, 102500, 874500),
    ):
        r = sets[p]["trials"][rule]
        assert r["metrics"]["base"]["net"] == net
        assert "budget" in r["gate"]["failed"]
        filled = [x for x in tickets if x["代码"] == p and x["标识"] == rule and x["口径"] == MODE["budget"]]
        (trade,) = [x for x in filled if -cents(x["净额元"]) > cents(x["单笔上限元"])]
        assert trade["开仓交易日"] == trade["平仓交易日"] == end
        assert (trade["开仓时刻"], trade["平仓时刻"]) == (start + " 21:00", end + " 09:00")
        assert cents(trade["事前风险元"]) == risk and -cents(trade["净额元"]) == loss
        assert int(trade["跳空止损"]) == 1


def test_additional_ten_market_readout_matches_both_trade_counts_and_costed_receipts():
    from structure_book import OUTCOME, RULES

    new = read(OUTCOME)
    rows = next(x["追加规则品种"] for x in sections() if "追加规则品种" in x)
    assert len(rows) == len(PRODUCTS)
    for row, p in zip(rows, PRODUCTS, strict=True):
        assert row[0] == NAMES[p]
        results = new["results"][p]
        assert int(row[-1]) == sum(x["paired"].get("crossed", 0) for x in results.values())
        for key, cell in zip(RULES, row[1:-1], strict=True):
            x = results[key]["metrics"]["base"]
            if x["trades"]:
                n, net = cell.split(" / ")
                assert number(n) == x["trades"] and number(net) * 100 == x["net"] == x["gross"] - x["fee"] - x["slip"]
            else:
                assert cell == "—" and x["net"] == 0
