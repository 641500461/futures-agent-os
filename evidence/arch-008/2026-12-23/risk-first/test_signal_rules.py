"""Both directions are reachable and all ten boundaries reject violations in synthetic fixtures."""

from dataclasses import replace, astuple

import pytest

from check_signals import alternative
from riskbase import LABELS
from triggers import Back, Features, signal


# Exact long-side trigger levels at scale 100. Other coordinates are fixed in the favorable direction.
POINTS = {
    "gap": {"opening": -2000, "since": -900},
    "snap": {"since": -2200, "move15": -200},
    "drive": {"move15": 1200},
    "night": {"hour": 1700},
    "relative": {"relative": 15000},
    "coil": {"hour": 1200},
    "fade": {"hour": -1800},
    "resume": {"hour": 900},
    "pull": {"hour": 900, "move15": -50},
    "lunch": {"before": -3000, "since": -1000},
}


@pytest.mark.parametrize("side", (1, -1))
@pytest.mark.parametrize("code", tuple(LABELS))
def test_each_direction_gate_and_amplitude(code, side):
    base = Features(-50, 100, 100, 2000, 3000, 1, 1000, 1100, 1000, 20000)
    favorable = replace(base, **POINTS[code])
    x = Features(*(n * side for n in astuple(favorable)))
    context = Back(100 * side, 20000 * side, 1100 * side, 9000, side, 0)
    veto = Back(-100 * side, -20000 * side, -1100 * side, 9000, -side, 0)
    for c, f, scale, expected in (
        (context, x, 80, (side, True)),
        (context, x, 100, (side, True)),
        (context, x, 120, (0, False)),
        (veto, x, 100, (side, False)),
        (context, replace(x, move5=-side), 100, (0, False)),
        (context, replace(x, move1=-51 * side), 100, (0, False)),
    ):
        assert signal(code, c, f, scale) == alternative(code, c, astuple(f), scale) == expected


def test_relative_fails_closed_without_six_products_with_prior_returns():
    x = Features(0, 100, 100, 2000, 3000, 1, 1000, 1100, 1000, None)
    c = Back(100, 20000, 1100, 9000, 1, 0)
    assert signal("relative", c, x) == alternative("relative", c, astuple(x), 100) == (0, False)
