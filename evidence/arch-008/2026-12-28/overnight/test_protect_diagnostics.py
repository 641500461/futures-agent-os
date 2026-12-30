"""Gap and entry attribution on synthetic cash paths."""

from types import SimpleNamespace
import pytest

from protect_rules import PP
from protect_diagnostics import gap_parts, leg_totals, fill_change


def make(key=1, day=1, gap=-6000, room=5000, reason="stop", fill=-6000):
    leg = SimpleNamespace(
        start=key,
        end=key + 60,
        reason=reason,
        carry=[[key + 60, gap, room]],
        gap=int(gap < -room),
        marks=[[1000], [fill]],
        costs=[[50, 50, 50, 50, 500, 500, 2]],
    )
    priced = SimpleNamespace(fee_in=50, fee_out=50, slip_in=500, slip_out=500, net=fill - 100)
    return SimpleNamespace(
        leg=leg, priced=priced, products=(PP,), months=("PP2109",), begin=day, end=day + 1, side=-1, cap=7500, risk=5200
    )


def test_gap_not_credited_beyond_target():
    t = make(gap=8500, reason="target", fill=6200)
    rec = gap_parts(t)[0]
    assert rec["opening"] == 8500 and rec["booked"] == 6200 and rec["over"] == 0
    z = leg_totals([t])
    assert z["jump"] == 6200 and z["other"] == 1000 and z["net"] == 6100


def test_cross_stop_records_damage_without_double_subtracting():
    t = make()
    r = leg_totals([t])
    assert r["over"] == 1000 and r["gap_stops"] == 1 and r["intraday_stops"] == 0
    assert r["breach"] == 0 and r["loss_over_plan"] == 1
    assert r["jump"] + r["other"] - r["fees"] - r["slip"] == r["net"] == -6100
    assert r["extra_tick_net"] == -7100
    t.leg.reason = "time"
    with pytest.raises(ValueError, match="GAP_STOP"):
        gap_parts(t)


def test_intraday_gap_is_separate():
    t = make(gap=0)
    t.leg.gap = 1
    t.leg.end += 5
    r = leg_totals([t])
    assert r["gap_stops"] == r["jump"] == 0 and r["intraday_stops"] == 1


def test_overlap_match_by_market_month_side_and_open():
    def book(*trades):
        return SimpleNamespace(orders=trades, cash=100000 + sum(t.priced.net for t in trades))

    a = book(make(), make(2))
    b = book(make(1, gap=-2000, fill=-4000), make(3, gap=1000, fill=4000, reason="target"))
    z = fill_change(a, b)
    assert z["shared"] == 1 and z["repriced"] == 2000 and z["identical"] == 0
    assert z["added"] == z["dropped"] == 1 and z["delta"] == 12000
    with pytest.raises(ValueError, match="UNIQUE_ENTRIES"):
        fill_change(book(make(), make()), b)
