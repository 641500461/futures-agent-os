"""Boundaries on the new research clocks. Synthetic unit tests here are never appended to any tape."""

from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import pytest
from session_source import prior, minute
from session_ledger import FIXED, RIDGE, ALL, books_for, yearly_choice
from session_learning import DIM, trained, predict, decide, forecasts, target
from session_source import CASES

P = "DCE.c"
D = "2023-01-03"
S = "DCE.c2305"


def create(day=D, side=1):
    t = minute(day, 575)

    def pair(pay):
        return [
            9000,
            500_000,
            [0, 1, 0, 0, 1, 1, 1, 1],
            [
                [t, t + 5, "stop", 0, 0, 0, 488000, [pay], [120, 120, 120, 120, 1000, 1000]],
                [t + 15, t + 25, "target", 0, 0, 0, 488000, [-pay], [120, 120, 120, 120, 1000, 1000]],
            ],
        ]

    return [day, S, "ready", [[[side, None], [1.0] * DIM, pair(5000), pair(-9000)], None, None]]


def test_ten_fixed_plus_five_fitted_distinct():
    assert len(FIXED) == 10 and len(RIDGE) == 5 and len(ALL) == 15
    assert sum(int(k.flat) for k in FIXED) == 4


def test_pricing_and_reverse_have_own_gate():
    rec = create()
    b, s = books_for(P, [rec], FIXED[0])
    assert s == 1 and set(b) == set(CASES) - {"flat"}
    assert b["base"].metric["net"] == 2760 and b["stress"].metric["net"] == 520
    assert b["reverse"].metric["net"] == -11240 and b["combined"].metric["net"] == -9480
    assert b["delay"].orders[0].leg.start - b["base"].orders[0].leg.start == 15
    assert b["reverse"].orders[0].side == -1
    assert b["base"].metric["ex3"] == 0
    rec[3][0][3] = [100001, 1, [], []]
    b, s = books_for(P, [rec], FIXED[0])
    assert b["base"].metric["trades"] == 1 and b["reverse"].stages["budget"] == 1


def test_probability_not_consulted_after_a_budget_rejection():
    rec = create()
    # Malformed path is unreachable. The cashbook must first check the actual budget.
    rec[3][0][2] = [100001, 1, None, None]
    b, _ = books_for(P, [rec], FIXED[0], cases=["base"])
    assert b["base"].stages == {"budget": 1}
    rec[3][0][2] = [450, prior.START + 1, None, None]
    b, _ = books_for(P, [rec], FIXED[0], cases=["base"])
    assert b["base"].stages == {"capital": 1}


def test_flat_and_swing_use_different_immutable_paths():
    row = create()
    old = deepcopy(row)
    a, _ = books_for(P, [row], FIXED[0])
    b, _ = books_for(P, [row], FIXED[1])
    assert row == old and a["base"].metric["net"] > 0 > b["base"].metric["net"]


def test_empty_or_unavailable_and_annual_cash_are_different():
    row = create(side=0)
    b, s = books_for(P, [row], FIXED[0])
    assert s == 0 and b["base"].stages["idle"] == 1
    c, _ = books_for(P, [row], FIXED[2])
    assert c["base"].stages["unavailable"] == 1
    empty, _ = books_for(P, [row], {"2023": None})
    assert empty["base"].stages["cash"] == 1


def training():
    return [create((date(y, 1, 1) + timedelta(days=i)).isoformat()) for y in [2021, 2022] for i in range(65)]


def test_fitting_respects_dates_constant_features_and_clipping():
    rows = training()
    a = trained(rows, 2023, RIDGE[0], 1)
    b = trained(rows, 2023, RIDGE[0], -1)
    assert a["n"] == 130 and a["active"] and b["active"]
    assert predict(a, [1000] * DIM) == pytest.approx(2760 / 9000)
    assert predict(b, [1000] * DIM) == pytest.approx(-11240 / 9000)
    assert decide([a, b], [1] * DIM)[0] == 1 and decide([a, a], [1] * DIM)[0] == 0
    assert decide([a, {"active": False}], [1] * DIM) == (0, None)
    assert not trained(rows[:119], 2023, RIDGE[0], 1)["active"]
    assert not trained(rows[:65] * 2, 2023, RIDGE[0], 1)["active"]
    with pytest.raises(ValueError, match="FUTURE_TRAINING"):
        trained([*rows, create()], 2023, RIDGE[0], 1)
    with pytest.raises(ValueError, match="PICK_FUTURE"):
        yearly_choice(P, [*rows, create()], 2023)
    record = create()[3][0][2]
    record[3][0][-2][0] = 10000000
    assert target(record, False) == 3
    record[3][0] = "band"
    assert target(record, False) == 0
    record[3][0] = "unresolved"
    with pytest.raises(ValueError, match="MISSING_LABEL"):
        target(record, False)


def test_revised_execution_never_revises_a_forecast():
    rows = training()
    models = [trained(rows, 2023, RIDGE[0], side) for side in (1, -1)]
    frozen = {"2023": {"through": "2022-12-30", "year": 2023, "models": {RIDGE[0].tag: models}}}
    r = create()
    f0 = forecasts([r], RIDGE[0], frozen)
    r[3][0][2:] = [None, None]
    assert forecasts([r], RIDGE[0], frozen) == f0
    frozen["2023"]["through"] = "2023-01-01"
    with pytest.raises(ValueError, match="MODEL_WINDOW"):
        forecasts([r], RIDGE[0], frozen)
