"""A narrower execution clock must resolve gaps, skip non-common opens, and charge all legs."""

import pytest
from market_scope import minute, prior
from contracts import setup, project
from subbar import fine_path
from specialized_rules import studies
from verify_five import intervals
from test_specialized import example, P, N, L, D


def original_and_fine():
    x = example()
    u = {}
    for key, rows in x.bars.items():
        u[key] = {r[0]: [[r[0] + dt, *r[1:]] for dt in (0, 5, 10)] for r in rows}
    return x, u


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("key", [0, 4])
def test_five_balanced_unchanged_economics(sign, key):
    x, f = original_and_fine()
    k = setup(x, 0, P, studies(P)[key], sign, None)
    r = project(x, 0, k, 2, 0)
    assert r == fine_path(x, f, 0, k, 2, 0)


def test_intrabar_jump_cannot_get_stale_stop():
    x, f = original_and_fine()
    k = setup(x, 0, P, studies(P)[0], 1, None)
    b = f[0, P, N][minute(D[0], 630)]
    b[1][2:6] = [707000] * 4
    x.bars[0, P, N][5][4] = 707000
    fine = fine_path(x, f, 0, k, 2, 0)
    assert fine["reason"] == "stop" and fine["gap"] and fine["end"] == minute(D[0], 635)
    assert fine["marks"][0][0] < project(x, 0, k, 2, 0)["marks"][0][0]


def test_late_trades_in_one_leg_cannot_buy_the_early_open():
    x, f = original_and_fine()
    k = setup(x, 0, P, studies(P)[4], 1, None)
    f[0, P, L][minute(D[0], 630)][0][6] = 0
    assert fine_path(x, f, 0, k, 2, 0) == "empty"
    assert isinstance(project(x, 0, k, 2, 0), dict)
    sub = f[2, P, L][minute(D[2], 540)]
    sub[0][6] = 0
    assert fine_path(x, f, 0, k, 2, 1)["end"] == minute(D[2], 545)
    for part in f[2, P, L].values():
        for r in part:
            r[6] = 0
    assert fine_path(x, f, 0, k, 2, 1) == "unresolved"


def test_all_windows_fit_provider_limit():
    windows = intervals()
    assert windows[-1][1] == len(prior.dates()[0]) and max((e - a + 4) * 37 * 3 for a, _, e, _ in windows) < 10000


@pytest.mark.parametrize("direction", [1, -1])
def test_soybean_oil_holding_across_the_trade_date_tick_change(direction):
    """Exercise the mixed pair of increments even when no historical fill straddles the change."""
    from types import SimpleNamespace
    from cashbook import price
    from fine_ledger import settlement
    from swing_paths import charges
    from market_scope import grid

    dates = ("2026-04-09", "2026-04-10")
    symbol = "DCE.y"
    before, after = [grid(symbol, d) for d in dates]
    assert (before, after) == (200, 100)
    quoted = settlement(symbol, dates, 0, 1, 800000, 800100, direction)
    assert quoted[:4] == charges(symbol, direction, 800000, 800100, before, after, False)
    assert quoted == (250, 250, 250, 250, 2000, 1000)
    leg = SimpleNamespace(marks=[[0], [1000 * direction]], costs=[[*quoted, 2]], thin=0)
    assert price(leg, "base").net == 1000 * direction - 3500
    assert price(leg, "stress").net == 1000 * direction - 7000
