"""Integer PP stages, late exits and aggregate cash must agree."""

from types import SimpleNamespace as Box
import pytest
import reg_rules as r
import reg_lots as lots
import reg_book as book


def fake(**kwargs):
    return Box(**({"tick": 500, "risk": 74000, "reserve": 900000, "p": r.PP, "k": book.LONGS[0]} | kwargs))


def test_reservation_boundaries():
    assert lots.allocation(fake(), r.START, "split") == (150000, 2, "attempt")
    assert lots.allocation(fake(), r.START - 1, "split")[1] == 1
    assert lots.allocation(fake(risk=74001), 2 * r.START, "split")[1] == 1
    assert lots.allocation(fake(reserve=4999001), r.START, "split")[1] == 1
    assert lots.allocation(fake(k="AV"), r.START, "split")[1] == 1
    assert lots.allocation(fake(risk=150001), r.START, "both2") == (150000, 0, "budget")
    assert lots.allocation(fake(), r.START, "unit")[1] == 1
    with pytest.raises(ValueError):
        lots.choose("split", 0.5)
    assert lots.choose("split", 1) == ("runner",)
    assert lots.choose("split", 2) == ("first", "runner")


def test_both_lots_pay_at_actual_close():
    def mock(end, values):
        return Box(start=101, end=end, marks=[[v] for v in values], gap=0, tie=0, thin=0, margin=90000, worst=-30)

    p = lots.Priced(1, 3, 5, 7, 0, 84, [84])
    q = lots.Priced(1, 3, 10, 10, 0, 66, [89, -10, -13])
    before = mock(150, [100])
    stay = mock(200, [100, -10, 0])
    x, g, parts = lots.combine([("first", before, p), ("runner", stay, q)])
    assert x.start == 101 and x.end == 200 and x.margin == 180000
    assert x.marks == [[100, 100], [0, -10], [0, 0]]
    assert g.pnl == [173, -10, -13] and g.net == 150 and g.fee_out == 6
    assert before.marks == [[100]] and len(parts) == 2
    with pytest.raises(ValueError):
        lots.combine([("first", stay, q), ("runner", before, p)])


def test_same_day_no_reuse_when_an_order_misses(monkeypatch):
    i = r.FIRST[2024]
    signals = [fake(i=i), fake(i=i, k="AV")]
    w = Box(agenda=lambda **kw: {i: signals})
    monkeypatch.setattr(lots, "resolve", lambda *args: "band")
    b = lots.execute(None, w, "split", "base", 2024, last=2024)
    assert b.flow == {"band": 1, "held": 1, "signals": 2}
    assert not b.orders and b.cash == r.START
