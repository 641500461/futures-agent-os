"""Offline cross-checks for the structural policies. All examples use invented receipts."""

import pytest
from swing_base import YEARS, START
from swing_export import csvbytes
from swing_paths import Result
from structure_book import ALL_CASES, evaluate, operate
from structure_rules import VARIANTS
from structure_export import write_rows
from verify_structure import cross_check

P = "DCE.pp"
KEY = "crossing"


def leg(cash, span):
    return Result(
        "stop", 1, 10, 100, 100, 100, 100, 500, 500, 543200, min(cash, 0), 0, 0, 0, 0, 3, [0] * (span - 1) + [cash]
    )


def make_history():
    entries = []
    for year in YEARS:

        def day(i, candidates, year=year):
            return [f"{year}-01-0{i}", P + "2505", True, candidates]

        # A loss shrinks the next cap, an occupied date cannot enter a second time.
        cases = {v: leg(-14500 if v != "flat" else -5000, 1 if v == "flat" else 2) for v in VARIANTS}
        allowed = [600, KEY, 1, 45000, 654000, cases]
        not_allowed = [600, KEY, 1, 120000, 654000, {}]
        missed = [675, KEY, -1, 50100, 654000, dict.fromkeys(VARIANTS, "band")]
        late = [870, KEY, -1, 50100, 654000, cases]
        entries.extend(
            [
                day(3, [not_allowed, missed, late]),
                day(4, [allowed]),
                day(5, [[600, KEY, 1, 100000, 654000, cases]]),
                day(6, []),
            ]
        )
    return entries


def test_budget_sequence_and_reconcile():
    data = make_history()
    record, book = evaluate(P, data, KEY)
    assert record["flow"] == dict(signals=30, budget=12, occupied=6, trades=6, band=6)
    assert record["paired"]["flat_net"] == -6200 * 6
    assert record["metrics"]["flat"]["trades"] == 12
    assert book.cash == START - 6 * 15700 and not record["bounds"]
    main, rows = write_rows(P, KEY, record)
    assert len(main) == 47 and len(rows) == 10 and len(rows[0]) == 26 and csvbytes([["1", "2"], ["甲", "乙"]])
    # Consumer checks the independently liquidated (not paired) intraday policy.
    for case in ALL_CASES[1:]:
        cross_check(P, data, KEY, case, record, [])
    record["metrics"]["flat"]["annual"]["2024"] += 1
    with pytest.raises(ValueError, match="STRUCT_CROSS"):
        cross_check(P, data, KEY, "flat", record, [])


def test_a_gap_may_exceed_cap_but_a_non_gap_cannot():
    data = make_history()
    r = data[0][3][-1][-1]
    r["base"] = leg(-110000, 2)
    with pytest.raises(ValueError, match="UNEXPLAINED_LOSS"):
        operate(P, data, KEY, "base")
    r["base"] = r["base"]._replace(gap=1)
    assert evaluate(P, data, KEY)[0]["metrics"]["base"]["breach"] == 1


def test_idle_policy_returns_all_cash():
    data = make_history()
    record, b = evaluate(P, data, "reclaim")
    assert b.cash == START and not b.orders
    assert record["gate"]["strong"] is False and not record["flow"]
    cross_check(P, data, "reclaim", "base", record, [])
