"""Unit and causal boundary checks without a provider, broker or database."""

from datetime import date, datetime, timezone
import pytest
from market_scope import PRODUCTS, FIRST, LAST, minute, prior, next_month, check_use, by_symbol, grid, costs
from panel import Panel, batches, before_decision
from contracts import setup, project, aligned
from specialized_rules import studies, direction
from swing_paths import run_path, parameters
from swing_tape import labels

P = "DCE.pp"
N = "DCE.pp2605"
L = "DCE.pp2609"
D = ("2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12")


def example():
    x = Panel(D, {d: {P: N} for d in D}, 0, len(D), {3})
    for i, d in enumerate(D):
        for code in (N, L):
            price = 710000 if code == N else 690000
            x.bars[i, P, code] = [
                [z, j, price, price + 100, price - 100, price, 800, 3000] for j, z in enumerate(labels(d, 225, None))
            ]
    return x


def test_scope_and_priors():
    assert next_month(P, "DCE.pp2709", "2027-03-08") == "DCE.pp2801"
    assert next_month("CZCE.CF", "CZCE.CF909", "2029-05-08") == "CZCE.CF001"
    assert next_month("SHFE.au", "SHFE.au2712", "2027-09-06") == "SHFE.au2802"
    days = (date(2026, 12, 18), date(2026, 12, 21))
    codes = [prior.lots(p, LAST)[0] for p in PRODUCTS]
    prev = datetime.combine(days[0], datetime.min.time())
    out = by_symbol(list(days), [(prev, *codes)])
    assert out[LAST] == dict(zip(PRODUCTS, codes, strict=True))
    with pytest.raises(ValueError):
        by_symbol(list(days), [(prev, *codes[::-1])])
    assert prior.dates()[0][batches()[0][0]] == FIRST and batches()[-1][1] == 1446
    with pytest.raises(ValueError, match="PARTIAL_WEEK"):
        check_use("2026-12-23", "CLOSED_WEEK", datetime(2026, 12, 23, 15, tzinfo=timezone.utc))
    with pytest.raises(ValueError, match="SOURCE_BOUNDS"):
        check_use("2020-12-31", "CLOSED_ARCHIVE", datetime(2026, 12, 23, 15, tzinfo=timezone.utc))


def test_rule_completeness_and_no_default_side():
    fields = {
        k: 0
        for k in "z curve_move migration am q night jump am_net escape build turn week eff channel d5 rel wick d10 d20 d3 retake place oi late reopen overnight_reject reject d60 range vol body".split()
    }
    keys = set()
    for p in PRODUCTS:
        for study in studies(p):
            keys.add((p, study.key))
            assert not direction(study, fields, fields, 5)
            if study.peer:
                assert direction(study, fields, None, 5) is None
    assert len(keys) == 70
    assert direction(studies(P)[4], dict(fields, z=-1.3, curve_move=1), None, 5) == 1


def test_late_bars_do_not_affect_terms_or_vote():
    x = example()
    k = setup(x, 0, P, studies(P)[0], 1, None)
    seq = x.bars[0, P, N]
    assert before_decision(seq, D[0])[-1][0] == minute(D[0], 585)
    for b in seq[4:]:
        b[2:6] = [500000] * 4
    assert k == setup(x, 0, P, studies(P)[0], 1, None)
    assert project(x, 0, k, 2, 0) == "band"


def test_directional_stop_including_gap_and_annual_cut():
    x = example()
    k = setup(x, 0, P, studies(P)[0], 1, None)
    assert k.distance == 4 * grid(P, D[0])
    assert project(x, 0, k, 6, 0)["reason"] == "cut"
    x.bars[1, P, N][0][2:6] = [705000] * 4
    leg = project(x, 0, k, 2, 0)
    assert leg["gap"] == 1 and leg["reason"] == "stop" and leg["marks"] == [[0], [-5000 * costs(P)[0].mult]]
    assert leg["start"] == minute(D[0], 630)


def test_pair_requires_two_executable_legs_and_common_clock():
    x = example()
    k = setup(x, 0, P, studies(P)[4], -1, None)
    assert k.symbols == (N, L) and k.dirs == (-1, 1)
    t = x.bars[0, P, L]
    t[5][6] = 0
    assert project(x, 0, k, 2, 0) == "empty"
    assert project(x, 0, k, 2, 1)["start"] == minute(D[0], 645)
    t[5][6] = 20
    # Extreme spread suggested by intrabar lows did not exist on either synchronized close.
    t[5][4] -= 5000
    a = project(x, 0, k, 2, 0)
    assert a["reason"] == "time" and len(a["costs"]) == 2 and all(sum(r) == 0 for r in a["marks"])
    t[5][5] -= 3000
    t[6][6] = 0
    t[7][2] -= 4000
    r = project(x, 0, k, 2, 0)
    assert r["reason"] == "spread" and r["end"] == t[7][0] and r["gap"] == 1
    assert len(aligned([t, [list(r) for r in t]])) == len(t) - 1


def test_roll_keeps_old_delivery_and_no_weekend_exit():
    x = example()
    k = setup(x, 0, P, studies(P)[4], 1, None)
    x.front[D[1]][P] = L
    r = project(x, 0, k, 4, 0)
    assert r["reason"] == "roll" and len(r["marks"]) == 2
    x.days = D[:1]
    a = project(x, 0, k, 4, 0)
    assert a["reason"] == "open" and all(t[1] == t[3] == t[5] == 0 for t in a["costs"])


@pytest.mark.parametrize("side", [-1, 1])
def test_frozen_reference_matches_previous_engine(side):
    x = example()
    study = studies(P, True)[-1]
    k = setup(x, 0, P, study, side, ({}, 21000, 710000, None, None))
    r = project(x, 0, k, 4, 0)
    prior_leg = run_path(
        P, N, D, 0, 3, side, parameters(P, "short", D[0], 21000, 710000), 710000, 4, 0, x.bars, lambda p, d: (N, 225)
    )
    assert [v[0] for v in r["marks"]] == prior_leg.marks
    assert r["costs"][0][:6] == list(prior_leg[3:9])
    assert r["margin"] == prior_leg.margin and r["reason"] == prior_leg.reason


def test_anchor_avoids_new_year_closure():
    from market_scope import after_close, anchor_after

    assert after_close("2021-12-31") == date(2022, 1, 4)
    assert anchor_after("2026-12-25", [date(2026, 12, 28)]) == date(2026, 12, 28)
    with pytest.raises(ValueError):
        anchor_after("2026-12-25", [])
