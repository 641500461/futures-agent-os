"""Coverage for the additional, explicitly non-qualifying diagnostics."""

from __future__ import annotations
from collections import Counter
from datetime import date
import pytest
from conditional import observed, train, label, select, inputs, affordable
from shared_capital import hold_first, select_offer
from weekly_distribution import sliding, longest, friday
from test_weekly import P, KEY, sample
from specialized_rules import studies
from market_scope import PRODUCTS
from specialized_tables import summary_label
from audit_prices import check_series


def test_estimates_never_inspect_a_current_or_later_cash_path():
    class RiskOnly(dict):
        def __getitem__(self, key):
            assert key != "paths"
            return super().__getitem__(key)

    forecasts = observed({"events": {P: {KEY: RiskOnly(side=1, risk=70000, reserve=300000)}}}, P)
    assert forecasts == {KEY: (1, 70000, 300000)}
    assert affordable(forecasts) == [KEY]
    keys = tuple(s.key for s in studies(P))
    assert len(inputs("2026-01-04", keys, forecasts, KEY)) == 20
    assert select("2026-01-05", P, forecasts, {"latest": "2025-12-31", "coeff": [-1] + [0] * 19}) == (None, KEY)
    assert select("2026-01-05", P, forecasts, {"latest": "2025-12-31", "coeff": [1] + [0] * 19}) == (KEY, KEY)
    with pytest.raises(ValueError, match="HOLDOUT_LEAK"):
        select("2026-01-05", P, forecasts, {"latest": "2026-01-01", "coeff": []})


def test_training_excludes_unknown_or_unclosed_outcomes():
    s = sample(True)
    with pytest.raises(ValueError, match="FUTURE_LABEL"):
        label(s[0]["events"][P][KEY], "2026")
    with pytest.raises(ValueError, match="TRAINING_END"):
        train(s, P, 2026)
    assert train(s, P, 2027)["status"] == "sparse"
    s[0]["events"][P][KEY]["paths"]["delay"] = "unresolved"
    assert train(s, P, 2027)["status"] == "incomplete"


def test_window_is_forward_ordered_even_for_no_entry_dates():
    assert friday("2026-12-21") == date(2026, 12, 25)
    assert longest([1, 0, 0, 0, 1, 0]) == 3
    assert sliding([0, 1, 2, 0, 1], 3) == [3, 3, 3]


def test_first_is_causal_and_book_checks_current_equity():
    assert list(hold_first({2023: None, 2024: "band", 2025: "flow", 2026: None}).values()) == [
        None,
        "band",
        "band",
        "band",
    ]

    def offer(rank, risk, margin):
        return (1, rank, PRODUCTS[rank], None, None, None, risk, margin)

    c = Counter()
    assert select_offer([offer(2, 9, 9), offer(0, 11, 3), offer(1, 9, 11)], 10, 10, c)[1] == 2
    assert c == dict(budget=1, margin=1)
    assert select_offer([offer(2, 7, 7), offer(0, 9, 9)], 10, 10, c)[1] == 0


def test_empty_and_incomplete_cannot_be_labelled_as_profitable():
    record = {"test": {"failed": ["incomplete"]}, "metrics": {"base": {"trades": 2, "net": 10}}}
    assert summary_label(record) == "路径不全"
    record["test"]["failed"] = []
    record["metrics"]["base"]["trades"] = 0
    assert summary_label(record) == "无成交"
    assert not check_series([])["paths"]
