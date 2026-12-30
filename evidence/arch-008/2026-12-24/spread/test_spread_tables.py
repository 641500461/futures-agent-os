"""Keep all variants visible, including empty ledgers. No historical profitability fixture."""

from collections import Counter
from copy import deepcopy
import csv
from io import StringIO
import pytest

from spread_source import DAYS, PRODUCTS, TIERS
from spread_eval import summarize, validate_book
from spread_account import Panel, operate
from spread_analysis import capacity, locate
from spread_exports import FILES, encode, profile, circumstances
from spread_increments import change
from spread_statistics import grade
from test_spread_account import offer


def test_synthetic_export_and_ledger_balances():
    p = PRODUCTS[0]
    entry = offer(0, [37000, -20000], 115000)
    tape = Panel(DAYS, {"Q1": (entry,) + (False,) * (len(DAYS) - 1)})
    out = {}
    smaller = {c: operate(tape, c, "Q1", 1000) for c in ("base", "stress")}
    record, current = summarize(tape, None, Counter(), out, "Q1-1500", "Q1", 1500, first=smaller, last=smaller)
    record["blocks"] = []
    record["gate"] = grade(record["metrics"], [])
    incr = {"Q1-1500": {}}
    for case, b in current.items():
        joint, _ = change(smaller[case], b)
        joint.update(low=None, corrected=None, joint=None)
        incr["Q1-1500"][case] = joint
    archive = [dict(day=DAYS[0], markets={p: {"signals": {"Q1": entry}}})]
    table = {k: [] for k in FILES}
    stats = dict(selection=dict(net="Q1-1500", ref="Q1-1500"), legs={}, different_curves=1)
    profile(table, archive, p, "Q1-1500", record, stats, incr)
    limits = [capacity([record], [(DAYS[0], "Q1", entry)], t) for t in TIERS]
    stats["capacity"] = {group: limits for group in ("all", "P", "Q", "T")}
    circumstances(table, {}, archive, p, stats)
    expected = {"signals": 1, "cases": 11, "annual": 6, "summary": 1, "trades": 1, "increments": 2}
    for name, rows in table.items():
        text = encode(name, rows).decode("utf-8-sig")
        if name in expected:
            assert len(list(csv.DictReader(StringIO(text)))) == expected[name]
    assert locate(archive, p, record, record["ledger"][0])[-1] == [15500]
    with pytest.raises(ValueError, match="TRADE_ATTRIBUTION"):
        altered = record["ledger"][0].copy()
        altered[5] += 1
        locate(archive, p, record, altered)


def test_second_leg_costs_reconciled_under_all_conditions():
    x = offer(0, [6000, -3000])
    x.update(months=["DCE.pp2105", "SHFE.fu2105"], products=["DCE.pp", "SHFE.fu"])
    for key, value in x["paths"].items():
        if len(value["costs"]) == 2:
            continue
        value["marks"] = [[6000, -3000], [-3000, 30000]]
        value["costs"].append([1150, 1140, 1170, 1160, 1000, 1000, 2])
        value["impact"] = [2000, 3000, 1190, 1140]
        value["thin"] = 1
    panel = Panel(DAYS[:2], {"P2": [x, False]})
    for case in ("base", "stress", "combined", "legging", "thin", "reverse", "quarter", "double"):
        book = operate(panel, case, "P2", 2000)
        validate_book(book, case)
    altered = deepcopy(book)
    altered.net[0] += 1
    with pytest.raises(ValueError, match="FINAL_BALANCE"):
        validate_book(altered, "double")


def test_explicit_rectangular_export():
    for title, labels in FILES.items():
        assert len(labels.split()) == len(set(labels.split()))
        with pytest.raises(ValueError, match="SHAPE"):
            encode(title, [["missing fields"]])
