"""Synthetic K lines here exercise invariants only and never enter empirical results."""

from datetime import date, timedelta
import pytest

from swing_base import PRODUCTS, grid, dates, src, lots, MAX_HOLD
from native import batches, universe, schedule, facts
from swing_features import indicators
from swing_rules import cross, signals, POOLS
from swing_paths import Terms, charges, parameters, run_path, duration, resolve, event_id


P = "DCE.pp"
S = "DCE.pp2405"
DAYS = ["2024-01-08", "2024-01-09", "2024-01-10", "2024-01-11"]
TERM = Terms(400, 500, 0, 800, 10000, 500000)


def bar(i, j, o=700000, h=700200, lo=699800, c=700000, v=10):
    return [src.minute_id(date.fromisoformat(DAYS[i])) + (540, 555, 885)[j], j, o, h, lo, c, v, 100]


def run(changes=None, side=1, term=TERM, age=2, delay=0, change=5):
    data = {(i, P, S): [bar(i, j) for j in range(3)] for i in range(4)}
    for (i, j), args in (changes or {}).items():
        data[i, P, S][j] = bar(i, j, *args)

    def contract(p, d):
        return (S if DAYS.index(d) < change else "DCE.pp2409"), 45

    return run_path(P, S, DAYS, 0, 3, side, term, 700000, age, delay, data, contract)


def test_calendar_complete_and_roll_outcomes_have_last_old_market():
    days, _ = dates()
    n = 0
    for lo, hi, end, y in batches():
        q = universe(days, lo, hi, end)
        for p in PRODUCTS:
            for i in range(lo, hi):
                symbol, minutes = lots(p, days[i])
                if not symbol:
                    continue
                n += 1
                assert len(schedule(days, i, minutes)) * 15 == minutes
                for j in range(i, min(i + MAX_HOLD, y) + 1):
                    assert j in q[p, symbol]
                    if lots(p, days[j])[0] != symbol:
                        break
    assert n == 14455 and len(set(event_id(h, 1, "base") for h in ["wave", "rider", "short"])) == 3


@pytest.mark.parametrize("side", [1, -1])
def test_jump_fill_and_partial_marks(side):
    o = 700000 - side * 1100
    result = run({(1, 0): (o, o + 100, o - 100, o)}, side)
    assert result.reason == "stop" and result.gap and len(result.marks) == 2
    assert result.marks == [0, -5500] and result.worst == -5500 and result.opening == result.closing == 100


def test_trail_never_widens_and_tightens_only_at_close():
    result = run({(0, 2): (700000, 701000, 699900, 701000), (1, 0): (700800, 701000, 700300, 700400)})
    assert result.reason == "stop" and result.moves == 1 and result.marks == [5000, -2500]
    assert not result.gap
    hold = run({(0, 2): (700000, 700100, 699700, 699700), (1, 0): (699800, 700100, 699500, 699900)})
    assert hold.reason == "stop" and hold.moves == 0 and sum(hold.marks) == -2000


def test_time_and_month_exit_before_future_extremes():
    result = run({(1, 0): (700100, 795000, 698000, 699000)}, change=1)
    assert result.reason == "roll" and result.marks == [0, 500]
    assert run().reason == "time" and run().bars == 7
    assert run(age=7).reason == "cut" and run(age=7).end_minute % 1440 == 885
    assert run({(1, 0): (699800, 700000, 699700, 699900, 0)}, change=1).end_minute % 1440 == 555


def test_stop_target_priority_at_open_and_within_bar():
    t = TERM._replace(target=600)
    a = run({(0, 0): (700000, 701000, 699000, 700000)}, term=t)
    assert a.reason == "stop" and a.tie == 1 and a.marks == [-2000]
    b = run({(1, 0): (700800, 701000, 699000, 700000)}, term=t)
    assert b.reason == "target" and not b.tie and sum(b.marks) == 3000
    assert resolve(-1, 700400, 699400, bar(0, 0, 699300, 701000, 699100), "roll")[:2] == ("target", 699400)


def test_no_price_no_entry_and_no_hidden_loss():
    bad = {(0, 0): (700000, 700000, 700000, 700000, 0)}
    assert run(bad) == "empty" and run(bad, delay=1).start_minute % 1440 == 555
    assert run({(0, 0): (701000, 701000, 700800, 700900)}) == "band"
    with pytest.raises(ValueError, match="NO_EXIT"):
        run({(3, 2): (700000, 700000, 700000, 700000, 0)}, age=4)
    assert run({(0, 1): (700000, 701100, 698700, 700000, 0)}).reason == "time"


def test_prices_in_cash_units_and_changing_step():
    assert charges("CZCE.CF", 1, 1200000, 1250000, 500, 500, True) == (430, 430, 430, 430)
    assert charges("SHFE.cu", 1, 7000000, 7000000, 1000, 1000, True) == (1751, 3500, 1751, 3499)
    assert grid("DCE.y", "2026-04-09") == 200 and grid("DCE.y", "2026-04-10") == 100
    plan = parameters("DCE.c", "wave", DAYS[0], 14000, 210000)
    assert (plan.distance, plan.band, plan.risk) == (1300, 700, 17480)
    assert duration("rider", "longer") == 40 and duration("wave", "shorter") == 9


def test_zero_volume_prefix_is_not_a_print():
    assert facts([bar(0, 0, 1, 2, 0, 1, 0), bar(0, 1)]) == (700000, 700200, 699800, 700000, 10, 100)


def test_all_decisions_use_completed_week_and_late_windows():
    t = date(2024, 6, 17)
    prev = [t - timedelta(days=i) for i in range(100, 0, -1) if (t - timedelta(days=i)).weekday() < 5][-61:]
    c = 700000
    daily = []
    for i, d in enumerate(prev):
        c += 100
        daily.append([src.minute_id(d), i, c - 100, c + 100, c - 200, c, 100, 200])
    last = [[daily[-1][0] + 810 + j * 15, j, c - 100, c, c - 200, c, 30, 200] for j in range(6)]
    f, den, ref = indicators(t.isoformat(), daily, last, (0, 0.04))
    assert f["week"] == round(5 / 3, 4) and den == 4200 and ref == c
    snap = {p: f.copy() for p in PRODUCTS}
    cross(snap)
    for p in PRODUCTS:
        assert snap[p]["rank"] == 0 and len(POOLS[p]) == 12
        assert signals(p, snap[p])["ribbon"] == 1
    daily[-1][0] = src.minute_id(t)
    with pytest.raises(ValueError, match="DAILY_CUTOFF"):
        indicators(t.isoformat(), daily, last, (0, 0.04))
