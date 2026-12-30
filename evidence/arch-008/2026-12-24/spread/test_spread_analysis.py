"""Analytic controls use the account curves, not the sum of overlapping tickets."""

from collections import Counter
import pytest

from spread_source import DAYS
from spread_account import Panel, operate, metrics
from spread_analysis import reference, quantile, capacity
from spread_eval import validate_book
from spread_increments import change
from test_spread_account import offer


def test_direct_increment_counts_lost_losses():
    data = [offer(0, [20000, -4500], 115000), offer(1, [-12000]), offer(2, [90000])]
    panel = Panel(DAYS[:3], {"P1": data})
    small = operate(panel, "base", "P1", 1000)
    large = operate(panel, "base", "P1", 1500)
    stats, net = change(small, large)
    assert stats["added_net"] == 14000 and stats["displaced_net"] == -13500
    assert sum(net) == 27500 and stats["ex3"] == stats["exyear"] == 0
    assert net == (20000 - 300 - 500, -4500 - 200 - 500 + 13500, 0)
    gate = {k: False for k in ("economic", "executable", "strong")}
    opportunities = [(DAYS[i], "P1", v) for i, v in enumerate(data)]
    rows = [dict(metrics={k: metrics(operate(panel, k, "P1", 1000)) for k in ("base", "stress")}, gate=gate)]
    c = capacity(rows, opportunities, 1000)
    assert c["fit"] == 2 and c["signals"] == 3 and c["fills"] == 2 and c["blocked"] == 1
    assert quantile([1, 4, 6, 9], 0.5) == 4
    assert quantile([], 0.5) is None


def test_independent_rebuild_rejects_mistaken_cash():
    panel = Panel(DAYS[:2], {"P1": [offer(0, [5500, -2000]), False]})
    book = operate(panel, "stress", "P1", 1500)
    validate_book(book, "stress")
    book.net[0] += 1
    with pytest.raises(ValueError, match="FINAL_BALANCE"):
        validate_book(book, "stress")


def test_reference_excludes_zero_sample_and_walk():
    def row(key, n, tier, net, ex3, breach=0):
        m = Counter(trades=n, net=net, ex3=ex3, breach=breach)
        return dict(key=key, tier=tier, metrics={"base": m, "stress": m})

    table = {
        "one": row("Q1", 29, 1000, 5000, 2000),
        "none": row("Q1", 0, 3000, 0, 0),
        "many": row("Q1", 30, 5000, 50, -50),
        "risky": row("Q1", 32, 1000, 500, 200, 1),
        "walk": row("walk", 60, 0, 10000, 6000),
    }
    assert reference(table) == dict(ref="many", net="one", group=0)
    del table["many"]
    assert reference(table)["ref"] == "risky"
