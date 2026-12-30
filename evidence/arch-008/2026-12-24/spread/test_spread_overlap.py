"""Avoid inflating evidence when independent accounts encounter the same market move."""

import pytest
from spread_overlap import Event, summary


def event(symbols=("A", "B"), side=1, cap=1000, closing=100, net=-2000, fee=7):
    return Event.create("2025-04-03", "2025-04-07", symbols, side, 10, closing, net, fee, 4, cap)


def test_same_order_or_reversed_labels_deduplicate_across_rules_but_not_opposite_risk():
    a = event()
    b = event(("B", "A"), -1)
    assert a.key() == b.key()
    assert summary([a, b])[:5] == (2, 1, 2, 1, 1)
    assert summary([a, event(side=-1), event(closing=101), event(net=-1999), event(fee=9)])[:5] == (5, 5, 5, 5, 1)


def test_group_failures_before_deduplicating_and_keep_distinct_days():
    same_trade = [event(cap=4000), event(), event(cap=2000)]
    assert summary(same_trade) == (3, 1, 1, 1, 1, -2000)
    assert summary([]) == (0, 0, 0, 0, 0, None)
    assert summary([event(symbols=("A",), cap=4000)]) == (1, 1, 0, 0, 0, None)
    with pytest.raises(ValueError, match="ECONOMIC_EVENT"):
        event(symbols=("A", "A"))
    with pytest.raises(ValueError, match="ECONOMIC_EVENT"):
        event(side=0)


def test_event_difference_uses_distinct_executions_and_not_duplicate_rules():
    from spread_overlap import changes

    old = [event(), event(cap=2000), event(side=-1)]
    updated = [event(symbols=("B", "A"), side=-1), event(closing=101), event(closing=101)]
    kept, added, lost = changes(old, updated)
    assert len(kept) == len(added) == len(lost) == 1
    assert added[0].exit == 101 and lost[0].legs[0] == ("A", -1)
    assert len(changes([], old)[1]) == 2
