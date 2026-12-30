"""Adversarial accounting examples, never used as market observations."""

from types import SimpleNamespace
import hp_rules as r
from hp_copper import segment, seams
from hp_cross import friction
from hp_delivery import concentration
from protect_paths import market


def test_never_scale_accounted_multi_lot_cash_again():
    # The inherited engine already multiplies marks by quantity and charges the extra hand one more tick.
    o = SimpleNamespace(
        signal=SimpleNamespace(i=0, tick=500),
        leg=SimpleNamespace(marks=[[10000], [2000]], costs=[[0] * 5 + [500]]),
        priced=SimpleNamespace(fee_in=200, fee_out=200, slip_in=1500, slip_out=1500, net=8600),
        quantity=2,
        reserve=25000,
    )
    row = friction("original", 2021, "base", SimpleNamespace(orders=[o], net=[8600]))[0]
    assert (row["gross"], row["lots"], row["one_more_per_side"]) == (12000, 2, 6600)


def test_weekend_gap_and_friday_reopening_with_same_exchange_date():
    f = market.minute("2025-12-12", 0)
    m = market.minute("2025-12-15", 0)
    o = SimpleNamespace(
        signal=SimpleNamespace(i=0, month="SHFE.cu2601", side=-1), leg=SimpleNamespace(start=f + 630, end=m + 600)
    )
    events = [
        ["2025-12-12", "recess", f + 690, f + 810, -10, 0],
        ["2025-12-15", "exchange", f + 900, f + 1260, -40, 0],
        ["2025-12-15", "morning", f + 1500, m + 540, 100, 0],
    ]
    rows = list(seams(o, {0: dict(gaps=events)}))
    assert [(z["boundary"], z["signed_move"]) for z in rows] == [("night_open", -40), ("weekend", 100)]
    missing = list(seams(o, {0: dict(gaps=[["2025-12-15", "exchange", f + 900, m + 540, -135, 1]])}))
    assert len(missing) == 1 and missing[0]["boundary"] == "no_night" and missing[0]["stop_gap"] == 1


def test_omission_cash_and_rebook_are_different_questions():
    entries = {
        ("A", 2021, "base"): [dict(month="m", net=20)],
        ("B", 2021, "base"): [dict(month="m", net=55), dict(month="n", net=-5)],
    }
    changes = {("A", "m"): 3, ("B", "m"): 4, ("B", "n"): 55}
    row, detail = concentration(entries, 2021, "base", "pair", "B", "A", "B", 30, changes, {"A": 20, "B": 50})
    assert row["less_best"] == -5 and row["after_best"] == 1 and row["positive_paths"] == 2
    assert detail[0]["queue"] == 6 and detail[1]["queue"] == 0
    assert not r.PLAN["promotion_eligible"]


def test_tail_residuals_are_signed_and_not_promoted():
    rows = [dict(date=d, n=v) for d, v in [("2024-09-15", 12), ("2025-10-01", -15), ("2026-09-01", 5)]]
    z = segment(rows, "n")
    assert (z["net"], z["outside_best"], z["outside_worst"], z["ex2025"]) == (2, -10, 17, 17)
