"""Artificial candles test accounting only. Research uses the archived exchange sessions."""

from types import SimpleNamespace
import pytest
from protect_rules import CU, PP, DAYS, base, market, accept
from protect_paths import initial, action_at, setup, flat, trajectory
from spread_signals import Market

S = "DCE.pp2105"
PRICE = 700000
R = 1000


def candles(i, seq):
    return [
        [market.minute(DAYS[i], t), 0, PRICE + o * 100, PRICE + h * 100, PRICE + low * 100, PRICE + c * 100, 7, 50]
        for t, o, h, low, c in seq
    ]


def replay(seq, kind, *, side=1, age=3, roll=False, final=False, quarter=False, through=False, buffer=0):
    days = DAYS[: len(seq)]
    v = {i: candles(i, a) for i, a in enumerate(seq)}
    tape = {(i, PP, S): {b[0]: b for b in bars} for i, bars in v.items()}
    x = SimpleNamespace(
        days=days,
        bars={(i, PP, S): data for i, data in v.items()},
        final={len(days) - 1} if final else set(),
        primary=lambda i, p: S if not roll or i == 0 else "DCE.pp2109",
    )
    k = SimpleNamespace(
        products=(PP,), symbols=(S,), dirs=(side,), refs=(PRICE,), bands=(300,), distance=R, trail=R * 2
    )
    return trajectory(
        x, tape, 0, k, kind, age, 630, quarter=quarter, trace=True, penetrate=through, friction=1000, buffer=buffer
    )


def session(mark=2, end=3):
    return [
        (630, 0, 2, -2, 0),
        (865, 0, max(mark, 0), min(mark, 0), mark),
        (870, mark, max(mark, end), min(mark, end), end),
        (885, end, end + 1, end - 1, end),
    ]


def copper():
    step = market.grid(CU, DAYS[0])
    c = 7000000
    am = tuple([market.minute(DAYS[0], t), 0, c, c + step, c - step, c, 10, 80] for t in (540, 555, 570, 585))
    return Market(CU, "SHFE.cu2105", step, (c,) * 61, 14 * 100 * step, am, 80, 5)


@pytest.mark.parametrize("side", [-1, 1])
@pytest.mark.parametrize("kind,factor", [("cap15", 3), ("cap", 4), ("cap25", 5)])
def test_target_rounds_away_from_fill_and_gap_is_not_improved(side, kind, factor):
    d, g = initial(side, PRICE, PRICE + side * 100, 1100, 100, kind)
    assert d == 1100 and g == ((11 * factor + 1) // 2) * 100
    assert action_at(g - 100, g, g - 100, -d, g, "", 100) is None
    assert action_at(g - 100, g + 100, g - 100, -d, g, "", 100) == (g, "target", 0, 0)
    assert action_at(g + 100, g + 200, g + 100, -d, g, "", 100) == (g, "target", 0, 0)
    assert action_at(-d, g + 100, 0, -d, g, "", 100) == (-d, "stop", 0, 1)
    assert action_at(-d - 200, g + 100, -d - 200, -d, g, "", 100) == (-d - 200, "stop", 1, 0)


@pytest.mark.parametrize("side", [-1, 1])
def test_fixed_stop_not_rebased_at_fill(side):
    a = copper()
    price = a.ref + 20 * a.step
    confirm = [market.minute(DAYS[0], 600), 0, price, price + 130 * a.step, price - 100 * a.step, price, 8, 1]
    k, band, cost = setup(a, [confirm], base.Intention(side, 615, 8, "fixed_gap", "B2"), {})
    nominal = (101 if side == 1 else 131) * a.step
    assert k.refs == (price,) and k.distance == nominal
    for delta in (-k.bands[0], 0, k.bands[0]):
        op = price + delta
        d, _ = initial(side, price, op, k.distance, a.step, "fixed_gap")
        assert op * side - d == price * side - nominal
        assert d * a.mult + cost <= k.risk == nominal * a.mult + band + cost
        assert initial(side, price, op, nominal, a.step, "local")[0] == nominal


def test_traded_through_is_distinct_and_keeps_stop_active():
    bars = [[(630, 0, 20, -2, 1), (635, 1, 2, -11, -9)]]
    assert replay(bars, "cap")["reason"] == "target"
    assert replay(bars, "cap", through=True)["reason"] == "stop"
    assert replay([[(630, 0, 21, -10, 0)]], "cap", through=True)["tie"] == 1


def test_gap_filter_is_decided_at_1430_then_actual_jump_is_measured():
    bars = [session(2, 8), [(540, -12, -11, -13, -12)]]
    hold = replay(bars, "fixed_gap", buffer=6000)
    assert hold["carry"] == [[market.minute(DAYS[1], 540), -10000, 9000]]
    assert hold["marks"] == [[4000], [-10000]] and hold["gap"]
    exit_early = replay(bars, "fixed_gap", buffer=6001)
    assert exit_early["checks"][0][1:] == [1000, "guard", 6000]
    assert exit_early["reason"] == "guard" and exit_early["carry"] == []
    assert exit_early["end"] == market.minute(DAYS[0], 885)
    missing = replay([[session()[0], *session(5, 8)[2:]]], "fixed_gap")
    assert missing["checks"][0][1:] == [None, "guard", None]


def test_guard_uses_completed_mark_and_weekday_only():
    assert not flat("fixed_week", "2021-01-07", 1000, 2000, 1200, 1000, 1200)
    assert flat("fixed_week", "2021-01-08", 1000, 2000, 1200, 1000, 1200) == "friday"
    assert flat("local_gap", "2021-01-07", 999, 2000, 1200, 1000, 1200) == "guard"
    assert flat("fixed_shield", "2021-01-07", 1999, 2000, 1200, 1000, 1200) == "shield"
    assert replay([session(11, 11)], "fixed_day")["reason"] == "day"


@pytest.mark.parametrize("side", [-1, 1])
def test_filters_never_flip_trade(side):
    assert accept("short", side, {}, {}) == (side < 0)
    assert accept("long", side, {}, {}) == (side > 0)
    assert accept("select_long", side, {"week": 1, "move20": -1}, {}) == (side < 0)
    assert accept("strong_long", side, {"strong": True}, {"significant": False}) == (side < 0)
    assert accept("week", side, {"week": side}, {})
    assert not accept("peer", side, {}, {"residual": 0})
    with pytest.raises(ValueError, match="UNPLANNED_FILTER"):
        accept("something", side, {}, {})


def test_unavailable_open_never_backfilled():
    assert replay([[]], "fixed_day") == "empty"
    assert replay([[(630, 4, 5, 4, 5)]], "fixed_day") == "band"
