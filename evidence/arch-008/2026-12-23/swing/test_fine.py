"""Small generated bar examples to compare clocks, path prices and roll exits. No empirical observations."""

from datetime import date, timedelta
from random import Random

import pytest

from fine_collect import contracts
from fine_ledger import aggregate, difference, thresholds, reconstruct, Protection
from native import batches
from swing_base import PRODUCTS, HOLDS, dates, lots, src
from swing_paths import parameters, duration, run_path

DAYS = [(date(2024, 5, 20) + timedelta(days=j)).isoformat() for j in range(5)]
P = "DCE.pp"
S = P + "2409"


def vector(i, j, o, h, lo, c, v=17):
    return [src.minute_id(date.fromisoformat(DAYS[i]), 9) + 15 * j, 0, o, h, lo, c, v, 200]


def fixed_clock(bars, side=1, kind="short", fine=False):
    levels = Protection(700000, 400, 500, 600, 800, 10000, 500000)
    return reconstruct(P, DAYS, 0, 4, S, {0: S}, {(0, S): bars}, levels, kind, side, "base", fine)


def test_inside_bar_clock_gap_worse_and_high_before_low():
    rows = [
        vector(0, 0, 700000, 700100, 699900, 700000),
        vector(0, 0, 699100, 699500, 699000, 699200),
        vector(0, 0, 699200, 699400, 699000, 699100),
    ]
    rows[1][0] += 5
    rows[2][0] += 10
    coarse = fixed_clock([aggregate(rows)])
    fine = fixed_clock(rows, fine=True)
    assert fine.gap and fine.marks == [-4500] and coarse.marks == [-2000]
    assert difference(coarse, fine)["gap"] == 1
    rows[0][3] = 700700
    fine = fixed_clock(rows, fine=True)
    coarse = fixed_clock([aggregate(rows)])
    assert coarse.tie and fine.reason == "target" and fine.marks == [3000]
    assert difference(coarse, fine)["reason"] == "target"
    rows[0][6] = 0
    assert aggregate(rows)[2] == 699100
    with pytest.raises(ValueError, match="TRIO_CLOCK"):
        aggregate(rows[::-1])
    with pytest.raises(ValueError, match="FINE_QUARTER"):
        difference(coarse, fine._replace(end_minute=fine.end_minute + 15))


@pytest.mark.parametrize("side", [-1, 1])
def test_both_price_axes_reconstruct_identical_quarterly_receipts(side):
    rng = Random(411057 + side)
    for trial in range(80):
        horizon = list(HOLDS)[trial % 3]
        mode = ["base", "shorter", "longer", "delay"][trial % 4]
        day = DAYS[0]
        history = [vector(0, 0, 700000, 700300, 699700, 700000) for _ in range(15)]
        leg = parameters(P, horizon, day, 600 * 14, 700000)
        terms = thresholds(P, day, history, horizon)
        assert tuple(terms)[1:] == tuple(leg)
        data = {}
        current = 700000
        for i in range(5):
            rows = []
            for j in range(5):
                start, close = (current + rng.randint(-3, 3) * 100 for _ in range(2))
                row = vector(
                    i,
                    j,
                    start,
                    max(start, close) + 100 * rng.randint(0, 4),
                    min(start, close) - 100 * rng.randint(0, 4),
                    close,
                )
                if j == 4:
                    row[0] += 285
                rows.append(row)
                current = close
            data[i, S] = rows
        active = {i: (S if i < 1 + trial % 6 else "DCE.pp2501") for i in range(5)}
        model = run_path(
            P,
            S,
            DAYS,
            0,
            4,
            side,
            leg,
            700000,
            duration(horizon, mode),
            int(mode == "delay"),
            {(i, P, s): v for (i, s), v in data.items()},
            lambda p, d: (active[DAYS.index(d)], 0),
        )
        rebuilt = reconstruct(P, DAYS, 0, 4, S, active, data, terms, horizon, side, mode, False)
        assert model == rebuilt


def test_fine_retrieval_covers_roll_exit_even_at_window_boundary():
    days = dates()[0]
    query = set()
    for lo, hi, _, _ in batches():
        for (p, s), active in contracts(days, lo, hi).items():
            for i in active:
                assert (p, s, i) not in query
                query.add((p, s, i))
    primary = rollover = 0
    for p in PRODUCTS:
        for i, d in enumerate(days):
            current = lots(p, d)[0]
            if not current:
                continue
            assert (p, current, i) in query
            primary += 1
            old = lots(p, days[i - 1])[0] if i and days[i - 1][:4] == d[:4] else None
            if old and old != current:
                assert (p, old, i) in query
                rollover += 1
    assert primary == 14455 and primary + rollover == len(query)


def test_only_confirmed_exit_and_risk_changes_can_be_applied():
    from five_check import reapply

    fill = fixed_clock([vector(0, 0, 700000, 700100, 699300, 699800)])
    assert reapply(fill, {"gap": 1, "marks": [-2200]}).gap
    for patch, code in (
        ({"start_minute": fill.start_minute + 5}, "BAD_FINE_FIELD"),
        ({"marks": [0, -2000]}, "FINE_CLOSE_DATE"),
        ({"gap": 0}, "UNCHANGED_DELTA"),
        ({"reason": "time", "gap": 1}, "FINE_EXIT"),
    ):
        with pytest.raises(ValueError, match=code):
            reapply(fill, patch)


@pytest.mark.parametrize("fine", [False, True])
def test_night_of_last_trading_date_is_not_a_year_end_cut(fine):
    plan = Protection(700000, 400, 500, 0, 800, 10000, 500000)

    def at(i, minute, volume=10):
        b = vector(i, 0, 700000, 700100, 699900, 700000, volume)
        b[0] += minute - 540
        return b

    series = {(0, S): [at(0, 540), at(0, 885)], (1, S): [at(0, 1260), at(1, 540), at(1, 885)]}
    actual = reconstruct(P, DAYS, 0, 1, S, {0: S, 1: S}, series, plan, "rider", 1, "base", fine)
    assert actual.reason == "cut" and actual.bars == 5 and actual.end_minute == at(1, 885)[0]
    series[1, S][0][2] = 699300
    actual = reconstruct(P, DAYS, 0, 1, S, {0: S, 1: S}, series, plan, "rider", 1, "base", fine)
    assert actual.reason == "stop" and actual.gap and actual.marks == [0, -3500]
    assert aggregate([at(1, m, 0) for m in (540, 545, 550)])[6] == 0
