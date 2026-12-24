"""Exported Chinese field names, fen rounding, exit causes and exposure dates."""

import csv
from io import StringIO
from medium_exports import COLUMNS, encode, cny, ledger, contrasts
from medium_source import INDEX
from medium_eval import evaluate
from medium_book import Policy
from collections import Counter
from test_medium_book import row, leg, PP, FIRST, feed
from medium_source import variants


def test_every_header_unique_and_money_is_exact():
    for k in COLUMNS:
        assert encode(k, []).startswith(b"\xef\xbb\xbf")
    assert cny(-1) == "-0.01" and cny(None) == "" and cny(567) == "5.67"


def test_one_costed_week_translates_transaction_to_cny():
    all_paths = {"h" + d + k: leg([1000, 2100]) for d in "+-" for k in variants(FIRST)}
    a = evaluate(feed({FIRST: {PP: row(PP, 1, all_paths)}}), Policy(PP, "trend", "hour"), Counter())
    tables = {k: [] for k in COLUMNS}
    a["gate"] = dict(economic=False, strong=False, failed=["sample"])
    ledger(tables, "one", a)
    contrasts(tables, "one", a)
    for k in tables:
        items = encode(k, tables[k])
        data = list(csv.DictReader(StringIO(items.decode("utf-8-sig"))))
        if k == "trades":
            assert INDEX[data[0]["入场交易日"]] == FIRST
            assert data[0]["净额元"] == "26.00" and data[0]["退出后权益元"] == "1000026.00"
        if k == "summary":
            assert data[0]["未通过原因"] == "不足30笔" and data[0]["保护退出"] == "1"
        if k == "turnover":
            assert len(data) == 2 and all(t["净额差元"] == "0.00" for t in data)
