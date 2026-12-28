"""Cross-check the published tables and prove diagnostic changes cannot alter annual selection."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from functools import cache

import pytest

from five_rules import HERE, PP, CU, PRODUCTS, NAMES, YEARS, DAYS, read
from five_source import INDEX
from five_eval import RESULT, BOTH, accounts
from five_diagnostics import OUTPUT
from five_common import OUTPUT as COMMON, DATES
from five_train import frozen
from five_labels import MARKETS, CASES, table
from five_fragility import OUTPUT as MISSED, proposals, offsets, room, lost
from five_slots import DEST, CONTROL, JOINT, plans, timing
from five_book import panel, verified_history, policy, operate


@cache
def dataset():
    return panel(verified_history())


@cache
def lookup():
    return read(RESULT)["accounts"]


def cents(s):
    cost = Decimal(s) * 100
    assert cost == int(cost)
    return int(cost)


def test_receipts_and_cutoffs_cover_only_agreed_days():
    assert len(DAYS) == 1446 and len(DATES) == 961
    assert DAYS[0] == "2021-01-04" and DAYS[-1] == "2026-12-21"
    assert len(read(INDEX)["parts"]) == 24
    assert set(read(INDEX)["coverage"]) == set(PRODUCTS)
    for y, v in frozen().items():
        assert v["through"] == max(d for d in DAYS if int(d[:4]) < y)
        assert v["days"] == sum(d <= v["through"] for d in DAYS)
        assert DAYS[v["days"]].startswith(str(y))
    assert sum(read(INDEX)["controls"].values()) == 926


def test_non_profitable_histories_keep_multiplicity_denominators():
    later = read(COMMON)
    assert later["family"] == 170 and later["length"] == len(DATES)
    assert sum(2 * len(q) for q in later["items"].values()) == 170
    for p, k in accounts():
        for c in BOTH:
            v = later["items"][p][k][c]
            assert v["net"] == lookup()[p][k]["recent"][c]["net"]
            assert bool(v["bounds"]) == (v["net"] > 0)
            for z in v["bounds"]:
                assert z["joint"] <= z["corrected"] <= z["low"] and z["draws"] == 200000


def test_csv_costs_and_cash_reconcile_in_whole_fen():
    balances = Counter()
    counts = Counter()
    for t in table(HERE / "trades.csv"):
        key = t["研究组"], t["账户"], t["成本"]
        assert cents(t["开仓前元"]) == 100000000 + balances[key]
        assert cents(t["计划风险元"]) <= cents(t["预算元"])
        assert cents(t["毛额元"]) - sum(
            cents(t[label]) for label in ("开仓手续费元", "平仓手续费元", "开仓滑点元", "平仓滑点元")
        ) == cents(t["净额元"])
        balances[key] += cents(t["净额元"])
        counts[key] += 1
    for p, n in accounts():
        for c in BOTH:
            m = lookup()[p][n]["metrics"][c]
            label = MARKETS[p], n, CASES[c]
            assert balances[label] == m["net"] and counts[label] == m["trades"]


def test_signals_and_budget_masks():
    s = Counter((v["研究组"], v["账户"]) for v in table(HERE / "signals.csv"))
    for p, n in accounts():
        m = lookup()[p][n]["metrics"]["base"]
        assert s[MARKETS[p], n] == m["signals"] == sum(v for k, v in m["flow"].items() if k != "signals")
    for p, n, c in ((PP, "PT-1500", "delay"), (CU, "B0-5000", "base"), (CU, "CA-5000", "stress")):
        losses = [
            e
            for e in table(HERE / "risk-events.csv")
            if (e["品种"], e["账户"], e["成本和时序"], e["另加分钟"]) == (NAMES[p], n, CASES[c], "0")
        ]
        assert len(losses) == lookup()[p][n]["metrics"][c]["breach"]
        assert all(cents(e["多亏元"]) == -cents(e["净额元"]) - cents(e["风险预算元"]) > 0 for e in losses)


@pytest.mark.parametrize("p,n,year", [(PP, "PT-5000", 2021), ("five", "rolling", 2023), ("first2", "anchor", 2023)])
def test_all_offsets_disjoint_and_no_suppressed_fill_substitution(p, n, year):
    q = policy(p, n, frozen())
    x = dataset()
    calendar = proposals(x, q, year)
    j = []
    b = operate(x, q, "stress", first=year, journal=j)
    assert calendar == sorted({r[0] for r in j})
    groups = offsets(calendar)
    assert len(groups) == 10 and sum(len(i) for i in groups) == len(set(calendar))
    stats = read(MISSED)[p][n][str(year)]["stress"]
    assert stats["days"] == len(calendar)
    assert stats["every_year"]["removed"] == lost(b)
    assert stats["cushion"] == room(b)
    assert stats["low"] == min(t["net"] for t in stats["trials"])
    assert stats["positive"] == sum(t["net"] > 0 for t in stats["trials"])
    assert all(len(t["annual"]) == sum(y >= year for y in YEARS) for t in stats["trials"])


def test_shared_slot_only_changes_predeclared_rules():
    booked = read(DEST)
    rules = list(plans())
    assert len({(p, n) for p, n, q in rules}) == len(rules) == 18
    for p, name, q in rules:
        anchor = policy(p, "anchor")
        assert set(anchor) == set(q)
        assert all(q[k] == anchor[k] for k in q if k not in (PP, CU))
        if name == CONTROL:
            assert q == anchor
        if name == JOINT:
            assert q[PP] == ("PT", 1500) and q[CU] == ("CA", 5000)
        for c in BOTH:
            v = booked[p][name]["2021"][c]
            assert sum(v["values"].values()) == v["net"] == sum(v["annual"].values())
            assert sum(v["overruns"].values()) == v["breach"]
            if name == CONTROL:
                assert v["net"] == lookup()[p]["anchor"]["metrics"][c]["net"]


def test_timing_control_leaves_three_other_products_and_all_exit_marks_unchanged():
    x = dataset()
    y = timing(x)
    assert x.days == y.days
    for p in PRODUCTS:
        if p in (PP, CU):
            assert y.signals[p] is x.signals[p]
        else:
            for old, new in zip(x.signals[p], y.signals[p], strict=True):
                for k, r in (old or {}).items():
                    assert new[k]["paths"]["plus5"] == new[k]["paths"]["plus10"] == r["paths"]["base"]


def test_frozen_income_tests_and_supplemental_checks_are_separate():
    refs = lookup()
    assert len(list(accounts())) == 71
    assert [(p, k) for p, k in accounts() if refs[p][k]["gate"]["strict_economic"]] == [(PP, "PT-5000")]
    assert all(not refs[p][k]["gate"]["full"] for p, k in accounts())
    assert not any(
        all(refs[p][k][period][c]["after_both"] > 0 for c in BOTH for period in ("metrics", "recent"))
        for p, k in accounts()
    )
    assert all(refs[PP]["PT-5000"]["recent"][c]["net"] == refs[PP]["PT-1500"]["recent"][c]["net"] for c in BOTH)
    assert read(OUTPUT)["limits"]["PT"]["base"]["same"] == 84
