"""Matched account, independent charges, and orientation controls, all in fen."""

from types import SimpleNamespace
import numpy as np
import pytest

from spread_source import DAYS, START
from spread_account import Panel, metrics, operate
from spread_allocation import stats, split, policy
from spread_control_source import standalone, bounds
from spread_direction import trials, signs, simulate, scalar
from spread_controls import format_metrics, HEAD


def paired(i, marks, flipped, side=-1, risk=30000):
    def outcome(m):
        if isinstance(m, str):
            return m
        return dict(
            start=i * 1440 + 630,
            end=(i + len(m) - 1) * 1440 + 700,
            through=DAYS[i + len(m) - 1],
            reason="spread",
            marks=m,
            thin=0,
            margin=400000,
            worst=min([sum(q) for q in m] + [0]),
            costs=[[120, 120, 121, 121, 1000, 1000, 2], [300, 300, 301, 301, 150, 150, 4]],
            gap=0,
            tie=0,
        )

    return dict(
        risk=risk,
        reserve=500000,
        products=["DCE.lh", "DCE.c"],
        months=["X", "Y"],
        side=side,
        paths={"base": outcome(marks), "reverse": outcome(flipped)},
    )


def test_split_without_resizing_and_different_fee_multipliers():
    trigger = paired(0, [[200000, -5000], [-2500, 1500]], [[0, 10000]])
    x = Panel(DAYS[:3], {"P2": [trigger, None, None]})
    for case, totals in (("base", (195260, -4400)), ("stress", (193016, -6508))):
        book = operate(x, case, "P2", 10000)
        r = split(book, case)["all"]
        assert (r["first"], r["hedge"]) == totals
        assert r["joint"] == r["short_net"] == sum(totals) == book.cash - START
        assert r["dd"] == book.metric["dd"] and r["pairs"] == 1 and not r["long"]
        assert len(format_metrics("P2", case, metrics(book))) == len(HEAD.split())
    assert stats([1000, 0, -1000, 0]) == (1000, 707, -1000)


def test_same_day_round_trip_charges_and_occupancy():
    event = paired(0, [[5000, -500]], [[0, 0]])
    x = Panel(DAYS[:2], {"P2": [event, None]})
    r = split(operate(x, "base", "P2", 1000), "base")["all"]
    assert (r["first"], r["hedge"], r["joint"]) == (2760, -1400, 1360)


def test_permute_prospective_sides_by_year_before_slots_budget_and_price_band():
    def first(year):
        return next(i for i, d in enumerate(DAYS) if d.startswith(str(year)))

    rows = [None] * len(DAYS)
    for year in range(2022, 2027):
        i = first(year)
        rows[i] = paired(i, [[-500000, 10000], [-50000, 10000]], [[1000, 1000]])
        rows[i + 1] = paired(i + 1, [[8000, 2000]], [[2000, -12000]], side=1)
        rows[i + 2] = paired(i + 2, [[200000, 10000]], [[3000, -8000]], side=1, risk=999999)
        rows[i + 3] = paired(i + 3, "band", "band")
        rows[i + 4] = paired(i + 4, [[6000, 1000]], [[-5000, -2000]], risk=1000001)
    x = Panel(DAYS, {"P2": rows})
    events = trials(x)
    assert len(events) == 20
    data = signs(events, x, 17)
    assert np.array_equal(data, signs(events, x, 17))
    assert np.all(data[:, 1] == -1) and np.all(data[:, 2] == 1)
    assert np.all(data.reshape((4, 5, 20))[:, :, 3:].sum(axis=1) == -1)
    for case in ("base", "stress"):
        pnl, trades = simulate(events, data, case)
        # The extra costs put the long control just below the 999999-fen threshold each year.
        assert trades[0] == 4 and trades[1] == 4 and trades[2] == (12 if case == "base" else 8)
        for col in range(20):
            m = scalar(x, events, data[:, col], case)
            assert (m["net"], m["trades"]) == (pnl[col], trades[col])
    rows[first(2023) + 3]["paths"]["base"] = "unresolved"
    with pytest.raises(ValueError, match="CONTROL_PRICING"):
        simulate(events, data, "base")


def test_contiguous_bounds_and_price_only_confirmation():
    assert [i for n in range(12) for i in range(*bounds(n)[:2])] == list(range(len(DAYS)))
    a = SimpleNamespace(ref=125, closes=[200, *range(100, 120)])
    assert standalone(a, dict(am_net=1, q=1)) == 1
    assert not standalone(a, dict(am_net=1, q=0))
    assert not standalone(a, dict(am_net=-1, q=1))
    a.ref = 99
    assert standalone(a, dict(am_net=-1, q=-1)) == -1
    a.ref = 100
    assert not standalone(a, dict(am_net=-1, q=-1))
    m = policy({str(y): {"pick": "P2-5000" if y == 2024 else None} for y in range(2023, 2027)})
    assert m == {2023: None, 2024: ("P2", 5000), 2025: None, 2026: None}


def test_completed_controls_reuse_existing_archive_before_provider_checks(tmp_path, monkeypatch):
    import spread_control_source as source

    monkeypatch.setattr(source, "STAGE", tmp_path / "absent")

    def never(*args, **kwargs):
        pytest.fail("A closed archive must not trigger collection or credentials")

    monkeypatch.setattr(source, "validate", never)
    monkeypatch.setattr(source.market, "history", never)
    assert source.run()["totals"]["paired"] == 158
    assert not source.STAGE.exists()
    with pytest.raises(ValueError, match="CONTROL_ARCHIVED"):
        source.worker(0)


def test_missing_or_invalid_part_in_closed_controls_does_not_trigger_download(tmp_path, monkeypatch):
    import spread_control_source as source

    monkeypatch.setattr(source, "STAGE", tmp_path / "absent")
    monkeypatch.setattr(source, "OUTPUT", tmp_path / "incomplete.json.gz")
    monkeypatch.setattr(source, "validate", lambda: pytest.fail("Unexpected provider path"))
    source.publish(source.OUTPUT, dict(data=[]))
    with pytest.raises(ValueError, match="CONTROL_READS"):
        source.run()
    assert not source.STAGE.exists()
