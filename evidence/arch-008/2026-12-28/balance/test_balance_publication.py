"""Proof for written findings, independent fee splits, complete coverage and delivered links."""

from collections import Counter
from csv import DictReader
from itertools import groupby
import re

from balance_rules import HERE, PREVIOUS, PP, CU, CF, HOG, Y, POINTS, BOTH, read
from balance_diagnostics import AUDIT
from balance_eval import CASH, RESULT, PAIR
from balance_joint import OUTPUT as JOINT
from balance_windows import OUTPUT as WINDOWS
from balance_bridge import OUTPUT as BRIDGE

PAIR_NAME, FOUR, DOUBLE = POINTS
WITH_CU = "AV.CA.HS.FL.YC.one"
WITH_TARGET = "AV.HS.FL.YT.one"


def rows(f):
    with f.open(encoding="utf-8-sig") as stream:
        return list(DictReader(stream))


def tables(file):
    raw = (HERE / file).read_text(encoding="utf-8")
    return [
        [[c.strip() for c in line.split("|")[1:-1]] for line in list(group)[2:]]
        for is_table, group in groupby(raw.splitlines(), lambda line: line.startswith("|"))
        if is_table
    ]


def money(x):
    return f"{x / 100:,.2f}".replace("-", "−")


def percent(x):
    return f"{x:.2f}%"


def test_main_table_agrees_with_accounts_and_fresh_window_series():
    ledger = read(CASH)["2021"]
    w = read(WINDOWS)
    lines = tables("README.md")[0]
    for row, n in zip(lines, (FOUR, WITH_TARGET, WITH_CU, DOUBLE, FOUR[:-3] + "two", PAIR_NAME), strict=True):
        base, stress = (ledger["scores"][n][c] for c in BOTH)
        j = ledger["daily"][n]["stress"]["journey"]
        assert row[1:] == [
            str(stress["trades"]),
            money(base["net"]),
            money(stress["net"]),
            percent(stress["pct"]),
            money(stress["dd"]),
            str(j["duration"]),
            str(w[n]["stress"]["summary"]["restart"]["loss"]),
        ]


def test_single_product_and_execution_tables():
    cash = read(CASH)
    _, single, delays = tables("README.md")
    for row in single:
        n = row[0].split()[-1]
        t = cash["2021"]["scores"][n]["stress"]
        assert row[1:] == [
            str(t["trades"]),
            money(t["net"]),
            money(t["dd"]),
            percent(t["winrate"]),
            f"{t['factor']:.2f}",
            money(cash["2023"]["scores"][n]["stress"]["after_both"]),
        ]
    for row, c in zip(delays, ("stress", "plus5_stress", "plus10_stress", "combined"), strict=True):
        assert row[1:] == [
            money(cash["2023"]["scores"][n][c][amount]) for n in (FOUR, WITH_TARGET) for amount in ("net", "after_both")
        ]


def test_coverage_and_turnover_are_previously_reconciled_counts():
    data = {r["代码"]: r for r in rows(PREVIOUS / "coverage.csv")}
    t = tables("METHOD.md")
    assert len(t) == 2
    for p, v in zip([PP, CU, HOG, CF, Y], t[0], strict=True):
        assert v == [
            data[p]["品种"],
            *[f"{int(data[p][k]):,}" for k in ("主力5分钟根数", "主力15分钟根数", "可判断日", "换月次数")],
        ]
    assert sum(int(x["主力5分钟根数"]) for x in data.values()) == 493845
    assert sum(int(x["换月次数"]) for x in data.values()) == 152


def test_no_statistical_or_eligibility_overstatement():
    accounts = read(RESULT)["accounts"]
    levels = read(JOINT)
    assert len(accounts) == 99
    assert sum(v["gate"]["cost_and_tail"] for v in accounts.values()) == 40
    assert [n for n, v in accounts.items() if "." not in n and v["gate"]["cost_and_tail"]] == ["AV"]
    assert sum(v["gate"]["family"] for v in accounts.values()) == 10
    assert not any(v["gate"]["stress_family"] or v["gate"]["full"] for v in accounts.values())
    for n, before, after in [(FOUR, -856544, -1616230), (WITH_TARGET, -642422, -471322)]:
        v = accounts[n]
        assert [min(z["corrected"] for z in v[k]["stress"]) for k in ("bounds", "recent_bounds")] == [before, after]
    for group in read(PAIR).values():
        for v in group.values():
            for c in BOTH:
                limits = v[c]["bounds"]
                assert not limits or min(block["corrected"] for block in limits) <= 0
    assert all(z["hypotheses"] == 514 for z in levels.values())
    assert [min(m["bounds"][j] for m in levels["2023"]["values"][WITH_TARGET]["stress"]) for j in (0, 1)] == [
        -1741487,
        99889,
    ]


def test_matched_opportunity_costs_and_calendar_effects():
    e = read(BRIDGE)["2021"]["stress"]
    ab = e["HS>" + PAIR_NAME]
    assert Counter((u["kind"], u["p"]) for u in ab["rows"]) == {("extra", CF): 73, ("extra", HOG): 1, ("lost", HOG): 11}
    assert sum(u["delta"] for u in ab["rows"] if u["p"] == CF) == 3059440
    assert sum(u["delta"] for u in ab["rows"] if u["p"] == HOG) == 671002
    assert e["SA>AV"]["delta"] == 40600 and e["SA.HS.FL.YC.one>" + FOUR]["delta"] == -41320
    assert e["CA>CR"]["delta"] == -3328664
    changes = e[WITH_CU + ">" + DOUBLE]
    assert changes["delta"] == -1610594 and all(q["day"].startswith("2024-07") for q in changes["rows"])
    assert list(read(PAIR)["2021"][FOUR + ">" + WITH_TARGET]["stress"]["annual"].values()) == [
        -220000,
        -654158,
        14600,
        81280,
        420000,
        408300,
    ]
    a = read(AUDIT)
    assert a["2021"]["stress"][FOUR]["without"][PP]["actual"] == -837200
    assert a["2023"]["stress"][FOUR]["without"][PP]["actual"] == 390420


def test_evidence_links_and_standalone_pages():
    book = [v for v in rows(HERE / "signals.csv") if v["账户"] == FOUR]
    assert len(book) == 287
    assert Counter(v["处理"] for v in book) == {
        "成交": 128,
        "开盘超价带": 4,
        "超风险预算": 12,
        "同日其他规则优先": 11,
        "已占仓": 132,
    }
    from decimal import Decimal

    capped = [v for v in book if Decimal(v["计划风险元"]) > Decimal(v["单笔限额元"])]
    assert Counter(v["品种"] for v in capped) == {"生猪": 18}
    assert sum(v["处理"] == "已占仓" for v in capped) == 6
    for fname in ("README.md", "METHOD.md"):
        targets = re.findall(r"\]\(([^)]+)\)", (HERE / fname).read_text(encoding="utf-8"))
        assert len(targets) > 10
        for t in targets:
            if not t.startswith("https://"):
                assert (HERE / t.split("#")[0]).is_file(), t
    assert len(list(HERE.rglob("*.html"))) == 7
    for p in HERE.rglob("*.html"):
        data = p.read_text(encoding="utf-8")
        assert "@@" not in data and "fetch(" not in data and "https://" not in data
        assert "default-src 'none'" in data and "data" in data
