"""Bar-path rules, gap accounting, roll priority and concentration on synthetic dates."""

from types import SimpleNamespace

import pytest

from five_rules import PP, CU, DAYS, Intention, market
from five_paths import trajectory, setup, flat
from spread_signals import Market

S = "DCE.pp2105"
PRICE = 700000
R = 1000


def candles(i, seq):
    return [
        [market.minute(DAYS[i], t), 0, PRICE + o * 100, PRICE + h * 100, PRICE + low * 100, PRICE + c * 100, 7, 50]
        for t, o, h, low, c in seq
    ]


def replay(seq, kind, *, side=1, age=3, roll=False, final=False, quarter=False):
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
    return trajectory(x, tape, 0, k, kind, age, 630, quarter=quarter, trace=True)


def session(mark=2, end=3):
    return [
        (630, 0, 2, -2, 0),
        (865, 0, max(mark, 0), min(mark, 0), mark),
        (870, mark, max(mark, end), min(mark, end), end),
        (885, end, end + 1, end - 1, end),
    ]


def test_day_flat_honors_quarter_and_not_earlier_mark():
    t = replay([session(2, 4)], "day")
    assert (t["reason"], t["end"]) == ("day", market.minute(DAYS[0], 885))
    assert t["marks"] == [[4 * 100 * 5]] and t["checks"][0][1] == 2 * 100 * 5


@pytest.mark.parametrize("side", [1, -1])
def test_intrabar_tie_is_a_stop(side):
    v = replay([[(630, 0, 25, -25, 0)]], "cap", side=side)
    assert (v["reason"], v["tie"], v["gap"], v["marks"]) == ("stop", 1, 0, [[-5 * R]])


@pytest.mark.parametrize("sign", [1, -1])
def test_favorable_gap_capped_at_target(sign):
    row = (540, 25, 28, 23, 24) if sign == 1 else (540, -25, -23, -28, -24)
    v = replay([session(0, 0), [row]], "cap", side=sign)
    assert v["reason"] == "target" and sum(x[0] for x in v["marks"]) == 10 * R


def test_real_gap_through_stop_and_roll_priority():
    loss = replay([session(), [(540, -15, -12, -16, -13)]], "hold", roll=True)
    assert (loss["gap"], loss["reason"]) == (1, "stop")
    assert sum(x[0] for x in loss["marks"]) == -15 * 100 * 5
    roll = replay([session(), [(540, 6, 13, -23, -8)]], "hold", roll=True)
    assert roll["reason"] == "roll" and sum(x[0] for x in roll["marks"]) == 6 * 100 * 5


def test_mark_does_not_peek_into_next_quarter():
    a = replay([session(9, 12)], "shield")
    assert a["reason"] == "shield" and a["marks"] == [[6000]]
    b = replay([session(10, 1), [(540, 3, 5, 2, 4)]], "shield", age=1)
    assert b["reason"] == "time"
    no_mark = replay([[session()[0], *session(12, 14)[2:]]], "protected")
    assert no_mark["checks"][0][1] is None and no_mark["reason"] == "shield"


def test_15_minute_check_uses_bar_ending_at_1430():
    bars = [(630, 0, 1, -1, 0), (855, 0, 11, 0, 10), (870, 10, 13, 0, 1), (885, 1, 2, 0, 1)]
    v = replay([bars, [(540, 0, 3, 0, 2)]], "shield", age=1, quarter=True)
    assert v["reason"] == "time" and v["checks"][0][1] == 5000


def test_fade_uses_only_first_three_afternoon_observations():
    assert replay([session(1, 8)] * 3, "fade")["reason"] == "fade"
    early = replay([session(5, 4), session(), session(), session()], "fade")
    assert early["reason"] == "time" and early["through"] == DAYS[3]
    assert not flat("fade", 2, 0, True, R)


def test_lock_is_effective_only_next_session():
    bars = [session(10, 11), [(540, -1, 1, -4, 0), (885, 0, 2, -2, 1)]]
    v = replay(bars, "lock", final=True)
    assert v["reason"] == "stop" and v["gap"] == 1 and v["marks"][0][0] == 5500
    assert replay(bars, "hold", final=True)["reason"] == "cut"


@pytest.mark.parametrize(
    "seq,expected", [([[]], "empty"), ([[(630, 4, 5, 4, 5)]], "band"), ([session()[:-1]], "unresolved")]
)
def test_no_fabricated_fills(seq, expected):
    assert replay(seq, "day") == expected


def test_truncated_path_cannot_fill_at_last_observed_close():
    with pytest.raises(ValueError, match="SHORT_REPLAY"):
        replay([[(630, 0, 1, -2, 0)]], "day")


def test_missing_main_quarter_blocks_annual_selection():
    from five_book import check_sessions, PRODUCTS

    data = {p: dict(main_days=1, main_bars=15, main_5m=45, main_empty=0) for p in PRODUCTS}
    check_sessions(data, 50, 51)
    data[CU]["main_empty"] = 1
    with pytest.raises(ValueError, match="MISSING_ACTIVE_QUARTER"):
        check_sessions(data, 50, 51)


def copper():
    step = market.grid(CU, DAYS[0])
    c = 7000000
    am = tuple([market.minute(DAYS[0], t), 0, c, c + step, c - step, c, 10, 80] for t in (540, 555, 570, 585))
    return Market(CU, "SHFE.cu2105", step, (c,) * 61, 14 * 100 * step, am, 80, 5)


@pytest.mark.parametrize("side", [-1, 1])
def test_copper_local_and_gap_budget(side):
    a = copper()

    def make(style):
        return setup(a, [], Intention(side, 600, 8, style, "B0"), dict(buffer=85000))

    u, v, w = make("hold"), make("local"), make("protected")
    assert v.distance == 40 * a.step and u.distance == 80 * a.step
    assert v.risk < u.risk and w.risk == v.risk + 85000
    assert u.reserve == v.reserve == w.reserve and w.trail == 2 * w.distance


def test_retest_measures_distance_from_its_own_confirmation():
    a = copper()
    c = a.ref + 100 * a.step
    row = [market.minute(DAYS[0], 600), 0, c, c + 200 * a.step, c - 58 * a.step, c, 10, 80]
    k = setup(a, [row], Intention(1, 615, 8, "protected", "B2"), dict(buffer=10000))
    assert k.distance == 59 * a.step and k.refs == (c,)
