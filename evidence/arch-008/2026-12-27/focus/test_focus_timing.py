from types import SimpleNamespace as Box

import pytest
from focus_rules import DAYS
from focus_timing import clock, substitute, profile, compare, Panel


def test_only_the_selected_minute_is_used_and_the_original_signal_is_immutable():
    x = Panel(DAYS[:3], {"C5": (None, False, dict(side=-1, paths={"base": "band", "delay": "empty"}))})
    tape = {DAYS[2]: list(range(16))}
    assert clock(630) == "10:30" and clock(645) == "10:45"
    assert substitute(x, 635, tape).tables["C5"] == (None, False, dict(side=-1, paths={"base": 5}))
    assert substitute(x, 645, tape).tables["C5"][2]["paths"] == {"base": 15}
    assert substitute(x, 630).tables["C5"][2]["paths"] == {"base": "band"}
    assert substitute(x, 645).tables["C5"][2]["paths"] == {"base": "empty"}
    with pytest.raises(ValueError, match="SLOT"):
        substitute(x, 629, tape)
    with pytest.raises(ValueError, match="SLOT"):
        substitute(x, 631)


def receipt(values, other, side=-1):
    n = sum(values)
    orders = [
        Box(
            begin=i,
            side=side,
            months=["SHFE.cu2105"],
            risk=500,
            cap=1000,
            leg=Box(end=i + 100, through=DAYS[i], gap=int(i == 0), reason="stop", marks=[[v + 90]]),
            priced=Box(net=v),
        )
        for i, v in enumerate(values)
        if v
    ]
    return (
        Box(days=DAYS[:3], orders=orders, cash=n + 5000),
        {DAYS[i]: "trades" if v else other for i, v in enumerate(values)},
        dict(net=n, annual={"2021": n}),
    )


def test_same_trade_can_move_while_a_skipped_winner_and_added_loss_both_reduce_net():
    a = receipt([100, 0, 600], "held")
    b = receipt([160, -130, 0], "band")
    totals, rows = compare(a, b)
    assert totals["same"] == dict(count=1, delta=60)
    assert totals["with_gap"] == 60 and totals["delta"] == -670
    assert totals["missed"]["delta"] == -600 and totals["added"]["delta"] == -130
    assert rows[1]["left"] == dict(state="held", net=0)
    assert rows[2]["right"] == dict(state="band", net=0)
    with pytest.raises(ValueError, match="SAME_SIGNAL"):
        compare(a, receipt([160, -130, 0], "band", 1))


def test_a_flat_year_is_neither_a_gain_nor_a_loss_and_every_clock_counts():
    snapshots = [
        dict(net=i + 4, annual={str(y): (i - 2 if y == 2025 else 2) for y in range(2021, 2027)}, after_both=i - 9)
        for i in range(16)
    ]
    r = profile(snapshots)
    assert (r["minimum"], r["median"], r["maximum"]) == (4, 11.5, 19)
    assert r["last_two"] == 3 and r["positive_all"] == 13 and r["loss"]["2025"] == 2
    assert r["intact"] == 6
    with pytest.raises(ValueError, match="ALL_MINUTES"):
        profile(snapshots[1:])
