"""Rule and timing checks independent of the real archive."""

from types import SimpleNamespace as Obj
import pytest
import slow_rules as s
import slow_collect as col
import slow_book as books
from next_select import screen


def test_bounds_and_deliveries():
    pairs = []
    for n, (lo, hi, end, year_last) in enumerate(col.BATCHES):
        x = col.create(n)
        pairs += s.DAYS[lo:hi]
        assert (end == hi + 50 or end == year_last + 1) and s.DAYS[end - 1][:4] == s.DAYS[lo][:4]
        assert all((len(x.days) - min(active) + 4) * 69 <= 10000 for active in x.keys().values())
    assert tuple(pairs) == s.DAYS
    assert col.BATCHES[15][2] == s.FIRST[2025]


def test_roll_adjusted_not_back_adjusted():
    def row(t, p, vol=1):
        return (t, 0, p, p, p, p, vol)

    a = col.join(0, row(0, 99), row(1, 100))
    b = col.join(a, row(1, 300), row(2, 301))
    assert b == 2
    assert col.join(a, row(1, 120), row(2, 121)) == b
    with pytest.raises(ValueError):
        col.join(a, row(1, 300, 0), row(2, 301))
    with pytest.raises(ValueError):
        col.join(a, row(2, 300), row(2, 301))


def test_complete_weeks_only():
    assert s.weekly(s.DAYS[:8], list(range(8)), s.DAYS[8]) == [4]
    assert s.weekly(s.DAYS[1:8], list(range(1, 8)), s.DAYS[8]) == []
    assert s.weekly(s.DAYS[1:11], list(range(1, 11)), s.DAYS[11]) == [9]
    assert s.week("2021-01-01") == s.week("2020-12-31")
    with pytest.raises(ValueError):
        s.weekly(s.DAYS[:8], list(range(8)), s.DAYS[7])


def test_intent_clock_never_needs_pnl():
    assert s.throttle(s.CF, 3, None)
    assert not s.throttle(s.CF, 19, 10)
    assert s.throttle(s.CF, 20, 10)
    assert not s.throttle(s.PP, 4, 0)
    assert s.throttle(s.PP, 5, 4)
    with pytest.raises(ValueError):
        s.throttle(s.PP, 2, 2)


def test_long_warmup():
    assert s.vote(s.CF, {"warm": 1}) == s.vote(s.PP, {"warm": 1}) == {}
    assert s.contrast([1] * 23 + [2], 8, 24) == 1
    assert s.contrast([1] * 24, 8, 24) == 0
    assert s.contrast([1] * 23 + [0], 8, 24) == -1


@pytest.mark.parametrize("side", [-1, 1])
def test_cotton_mirrors(side):
    z = {k: side for k in "week d40 am r10 lastweek trend r20 b10 b20 fake vs edge counter d60 b1".split()}
    z.update(warm=0, narrow=1, range=1, active=1, build=1, oi=1)
    assert s.vote(s.CF, z) == {f"S{i}": side for i in range(1, 8)}
    z.update(build=-1)
    assert s.vote(s.CF, z) == {f"S{i}": side for i in (1, 2, 3, 5, 6, 7, 8)}
    z.update(am=-side)
    assert s.vote(s.CF, z) == {"S3": side}


def test_polymer_strictly_long():
    z = {k: 1 for k in "am week half r20 above b40 trend narrow b10 d60 positive vs low turn build active".split()}
    z.update(slope=0, warm=0, night=-1, d5=-1)
    assert s.vote(s.PP, z) == {f"L{i}": 1 for i in range(1, 9)}
    z.update(positive=0)
    assert not {"L4", "L8"} & set(s.vote(s.PP, z))
    z.update(slope=1)
    assert "L8" in s.vote(s.PP, z) and "L4" not in s.vote(s.PP, z)
    z.update(week=-1, half=0)
    assert not s.vote(s.PP, z)


def test_incumbent_first_only_at_same_decision():
    def item(code, t):
        return Obj(i=45, p=s.PP, k=code, risk=300, cut=t)

    assert books.sort_key(item("AV", 600)) < books.sort_key(item("L1", 600))
    assert books.sort_key(item("L1", 600)) < books.sort_key(item("AV", 690))


def test_no_screen_relaxation():
    early = dict(trades=12, positive_years=2, ex1=1, safe=True, delay=dict.fromkeys(books.LAG, 100))
    later = dict(trades=2, net=1, safe=True, delay=dict.fromkeys(books.LAG, -99))
    assert screen(early, later) == []
    assert screen({**early, "ex1": 0}, later) == ["without_best"]
    assert screen(early, {**later, "net": 0}) == ["check_net"]
    assert screen(early, {**later, "delay": dict.fromkeys(books.LAG, -100)}) == ["all_delays"]
