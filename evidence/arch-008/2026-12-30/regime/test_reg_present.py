"""Verify numerical claims separately from the HTML generator and admission code."""

from collections import Counter, defaultdict

import reg_rules as r
from reg_output import read_rows


def rows(file):
    return read_rows(r.HERE / (file + ".csv"))


def test_displayed_annual_results_reconcile_with_books():
    totals = defaultdict(Counter)
    books = r.read(r.HERE / "overview-result.json")["accounts"]
    assert len(books) == 97 and not any(b["gate"]["full"] or b["qualified"] for b in books.values())
    screens = rows("screen")
    assert len(screens) == 40 and sum(row["stress"] > 0 for row in screens) == 20
    assert [row["account"] for row in screens if row["early_pass"]] == ["PL2"]
    unique = set()
    for row in rows("annual"):
        key = row["account"], str(row["restart"]), row["cost"]
        k, start, cost = key
        year = str(row["year"])
        assert (*key, year) not in unique
        unique.add((*key, year))
        book = books[k]["baseline"][start][cost]
        assert row["count"] == book["counts"][year]
        assert row["gross"] - row["fee"] - row["slip"] == row["net"] == book["annual"][year]
        for field in ("gross", "fee", "slip", "net", "wins", "lots"):
            totals[key][field] += row[field]
    assert len(unique) == 2328 and len(totals) == 582
    for (k, start, cost), accum in totals.items():
        book = books[k]["baseline"][start][cost]
        assert all(book[field] == value for field, value in accum.items())


def test_rolling_windows_and_disjoint_offsets():
    windows = rows("windows")
    assert len(windows) == 97 * 3 * 7
    counts = {}
    for row in windows:
        n = len(r.DAYS) - r.FIRST[row["restart"]] - 251
        assert n == row["n"] == row["positive"] + row["zero"] + row["negative"]
        if row["case"] == "stress" and row["restart"] == 2021:
            counts[row["account"]] = row["positive"]
    assert [counts[k] for k in ("C05", "audit-F", "AV", "AV+PL2")] == [757, 1019, 1018, 948]

    contrasts = rows("window-pairs")
    blocks = rows("partitions")
    assert len(contrasts) == len(blocks) == 87 * 3 * 2
    for old, new in zip(contrasts, blocks, strict=True):
        assert all(old[f] == new[f] for f in ("rule", "comparison", "before", "after", "restart", "cost"))
        n = len(r.DAYS) - r.FIRST[new["restart"]]
        assert old["count"] == old["better"] + old["worse"] + old["tied"] == n - 251
        assert new["size"] == 252
        assert (new["length"], new["offsets"] - 1) == divmod(n, 252)
    copper = next(x for x in blocks if x["rule"] == "all" and x["cost"] == "stress" and x["restart"] == 2021)
    ledger = r.read(r.HERE / "windows.json.gz")
    left, right = (ledger[k]["ledger"]["stress"] for k in ("C05", "audit-F"))
    assert len(left) == len(right) == 1195
    assert sum(u[5] > v[5] for u, v in zip(left, right, strict=True)) == 1108
    benefits = [sum(left[i][5] > right[i][5] for i in range(offset, 1195, 252)) for offset in range(187)]
    assert (copper["protected_min"], copper["protected_max"]) == (min(benefits), max(benefits)) == (4, 5)


def test_cannot_count_the_same_gap_again_or_claim_a_monthly_hedge():
    entries = rows("overruns")
    dated = {(e["contract"], e["trade_day"], e["through"]) for e in entries if e["case"] != "reverse"}
    assert dated == {("DCE.pp2505", "2025-04-02", "2025-04-07"), ("DCE.pp2605", "2026-03-16", "2026-03-17")}
    for e in entries:
        assert e["planned"] <= e["cap"] < -e["net"] and e["excess"] == -e["net"] - e["cap"]
        if e["case"] in ("base", "stress"):
            assert e["rule"] == "PL1" and e["quantity"] == 2 and e["trade_day"] == "2025-04-02"
        if e["trade_day"] == "2026-03-16":
            assert e["case"].startswith(("plus5_", "plus10_")) and e["quantity"] == 1
    losing_months = [
        v for v in rows("losing-months") if v["rule"] == "PL2" and v["restart"] == 2021 and v["cost"] == "stress"
    ]
    assert len({v["month"] for v in losing_months}) == len(losing_months) == 7
    assert all(v["incumbent"] < 0 and v["combined"] - v["incumbent"] == v["change"] for v in losing_months)
    assert sum(v["change"] > 0 for v in losing_months) == 1
    assert sum(v["change"] < 0 for v in losing_months) == 2
    assert sum(v["change"] for v in losing_months) == -55800
