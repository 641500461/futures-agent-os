"""Omissions operate on proposals. The explicitly retrospective test deletes one winner per year."""

from types import SimpleNamespace as Item
from protect_book import Panel, Spec
from protect_missed import selected, proposal_calendar, mask
from protect_rules import PP, CU, DAYS


def test_shared_signal_day_counts_once_and_no_side_effects():
    a = Panel(DAYS[:4], {PP: ({"A": 1}, None, {"A": 2}, None), CU: ({"B": 1}, None, {"X": 5}, {"B": 1})})
    spec = Spec("five", "fixture", ((PP, "A", 1500), (CU, "B", 5000)), 2, 5000)
    dates = proposal_calendar(a, spec, 2021)
    assert dates == [0, 2, 3]
    b = mask(a, {PP: [0], CU: [0]})
    assert proposal_calendar(b, spec, 2021) == [2, 3]
    assert proposal_calendar(a, spec, 2021) == dates
    assert proposal_calendar(a, spec, 2023) == []


def test_largest_positive_only_and_one_product_on_ties():
    def t(p, i, value):
        return Item(begin=i, products=(p,), priced=Item(net=value))

    account = Item(
        days=["2023-01-03", "2023-01-04", "2024-01-01", "2025-01-02"],
        orders=[t(CU, 1, 65), t(CU, 0, 65), t(PP, 0, 65), t(CU, 2, 0), t(PP, 2, -3), t(CU, 3, 2)],
    )
    cells, skip = selected(account, 485)
    assert set(cells) == {"2023", "2025"}
    assert dict(skip) == {PP: {485}, CU: {488}}
