"""Tests for structure-first execution, including the trading date clock and strict pre-entry cap."""

from datetime import date, timedelta
from random import Random
import pytest
from structure_rules import CLOCKS, SLOTS, Setup, limits, pattern, trajectory
from swing_base import src


P = "DCE.pp"
S = P + "2501"
DATES = [(date(2024, 9, 9) + timedelta(days=i)).isoformat() for i in range(8)]
PRIOR = dict(d20=1, weekly=0.5, slow=0.5)


def row(day, minute, start=700000, top=700200, low=699800, close=700000, volume=20):
    return [src.minute_id(date.fromisoformat(DATES[day])) + minute, 0, start, top, low, close, volume, 100]


def background(t, clock):
    slots = [n for n in SLOTS if n < clock][-12:]
    return [row(t, n) for n in slots]


@pytest.mark.parametrize("time", CLOCKS)
def test_information_at_signal_cutoff_and_break(time):
    bars = background(0, time)
    bars[-2] = row(0, time - 10, 700100, 700100, 699800, 699900)
    bars[-1] = row(0, time - 5, 699900, 700500, 699800, 700400, 40)
    assert set(pattern(PRIOR, bars, time)) == {"crossing", "resumption"}
    assert pattern(dict(d20=-1, weekly=-1, slow=-1), bars, time) == {}
    bars[-1][6] = 0
    assert pattern(PRIOR, bars, time) == {}
    bars[-1] = row(0, time - 5, 699800, 700100, 699500, 700100, 40)
    signal = pattern(PRIOR, bars, time)
    assert signal["reclaim"].edge == 699500 and signal["reclaim"].side == 1
    bars[-1][0] += 5
    with pytest.raises(ValueError, match="SETUP_PREVIOUS_HOUR"):
        pattern(PRIOR, bars, time)


def market():
    return {(i, S): ([row(i - 1, 1260)] if i else []) + [row(i, n) for n in SLOTS] for i in range(8)}


def fill(data, case="base", end=7, contract=8, side=1):
    proposal = Setup(side, 700000, 700000 - side * 400, 400)
    rule = limits(P, DATES[0], proposal)
    return trajectory(
        P,
        DATES,
        0,
        end,
        S,
        data,
        600,
        proposal,
        rule,
        case,
        active=lambda p, d: (S if DATES.index(d) < contract else P + "2505", 0),
    )


def test_strict_band_and_separate_clocks():
    rule = limits(P, DATES[0], Setup(1, 700000, 699600, 400))
    assert rule.band == 100 and rule.distance == 500 and rule.risk == 5400
    assert limits("SHFE.au", DATES[0], Setup(1, 70000, 69700, 400)).risk > 100000
    data = market()
    data[0, S][0] = row(0, 540, 700000, 702000, 694000, 700100)
    assert fill(data).reason == "time" and len(fill(data).marks) == 6
    assert fill(data, case="flat").end_minute % 1440 == 895
    assert len(fill(data, case="longer").marks) == 8
    assert len(fill(data, case="shorter").marks) == 4
    assert fill(data, end=1).end_minute == row(1, 885)[0]
    assert fill(data, contract=1).end_minute == row(0, 1260)[0]
    assert fill(data, case="delay").start_minute == row(0, 610)[0]
    data[0, S][13] = row(0, 605, 700200, 700400, 700200, 700300)
    assert fill(data) == "band" and fill(data, case="delay").reason == "time"
    data[0, S][13][-2] = 0
    assert fill(data) == "empty"


@pytest.mark.parametrize("side", [-1, 1])
def test_frozen_stop_priced_at_worse_open(side):
    data = market()
    px = 700000 - side * 1500
    data[1, S][0] = row(0, 1260, px, px + 100, px - 100, px)
    result = fill(data, side=side)
    assert result.gap and result.reason == "stop" and result.marks == [0, -7500]
    assert fill(data, case="reverse", side=side).marks[1] == 0
    data = market()
    data[0, S][13] = row(0, 605, 700000, 701000, 699000, 700000)
    assert fill(data, side=side).marks == [-2500]


def test_mirror_signed_setups():
    rnd = Random(775)
    n = 0
    for i in range(200):
        rows = background(0, 600)
        for bar in rows:
            o, c = [700000 + rnd.randrange(-5, 6) * 100 for _ in range(2)]
            bar[2:7] = [o, max(o, c) + 100, min(o, c) - 100, c, rnd.randrange(1, 200)]
        mirror = [[t, h, 1400000 - o, 1400000 - b, 1400000 - a, 1400000 - c, n, r] for t, h, o, a, b, c, n, r in rows]
        left = pattern(PRIOR, rows, 600)
        right = pattern({k: -v for k, v in PRIOR.items()}, mirror, 600)
        assert set(left) == set(right)
        for key, signal in left.items():
            flipped = right[key]
            assert flipped.side == -signal.side and flipped.edge + signal.edge == 1400000
            n += 1
    assert n > 10
