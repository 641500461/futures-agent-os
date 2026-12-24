from medium_book import Policy, run
from medium_eval import trades, matched, audit_book
from test_medium_book import FIRST, feed, row, leg, PP
from medium_source import START


def test_matched_keeps_the_entry_cost_and_does_not_invent_reentry():
    item = leg([1000, 2100])
    x = feed({FIRST: {PP: row(PP, 1, {"h+main": item, "h+fast": leg([800])})}})
    a = run(x, Policy(PP, "trend", "hour"), "base")
    t = trades(a)[0]
    assert t["before"] == START and t["end"] == FIRST + 1 and t["pnl"] == [750, 1850]
    diff = matched(x, a)
    assert diff["same_fast"] == 300 and diff["advantage"] == 2300 and diff["better"] == 1
    assert audit_book(a, "base", True) == 1
