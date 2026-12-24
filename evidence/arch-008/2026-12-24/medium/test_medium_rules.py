"""Dates outside the signal prefix and outcome records cannot affect direction or vol regime."""

from __future__ import annotations
from copy import deepcopy
import pytest
from medium_source import PRODUCTS, IDEAS
from medium_rules import profile, ranked, specific, signals, regime, panel, adjusted


def sample():
    return dict(
        weekly=0.5,
        week=0.2,
        hour=0.08,
        q15=0.04,
        m1=0.1,
        m5=0.2,
        eff=0.3,
        d3=0.5,
        wpos=0.45,
        d5=0.8,
        channel=0.6,
        rsi=0.3,
        loc=0.75,
        retake=1,
        vol=1.2,
        failed=0,
        oi=0.05,
        rel=0.9,
        wick=0.3,
        level24=0.2,
        level55=0.6,
    )


def test_vol_rank_lags_and_no_lookahead():
    x = list(range(1, 126))
    assert profile(x)["percentile"] == 1 and profile(x[::-1])["percentile"] == 0
    assert profile([42] * 125)["percentile"] == 0.5
    with pytest.raises(ValueError):
        profile(x[:-1])
    assert regime(0.25) == "quiet" and regime(0.75) == "turbulent" and regime(0.5) == "normal"
    r = {p: [None] + [k + 1 for k in range(150)] for p in PRODUCTS}
    copy = deepcopy(r)
    for p in PRODUCTS:
        copy[p][136:] = [None] * 15
    assert panel(r, 136) == panel(copy, 136)
    assert panel(r, 126)["DCE.pp"]["rank"] == 0
    assert "DCE.lh" not in panel(r, 126)
    assert all(v["rank"] == 0 for v in panel(r, 136).values())


def test_relative_tail_ties_are_excluded():
    assert ranked(2, [2, 2, 2, 1, 0, -1, -2, -3, -4, -5]) == 0
    assert ranked(1, [2, 1, 0, -1, -2, -3, -4, -5, -6, -7]) == 1
    assert ranked(-7, [2, 1, 0, -1, -2, -3, -4, -5, -6, -7]) == -1


def test_linear_peer_controls_are_fit_before_the_last_month():
    x = [500, -300, 400, -200, 500] * 25
    assert adjusted(x, x) == 0
    changed = x.copy()
    changed[-20:] = [z + 100 for z in x[-20:]]
    assert adjusted(changed, x) > 0
    assert adjusted([1] * 125, [1] * 125) is None


def test_rule_universe_does_not_imply_a_trade():
    f = sample()
    curr = panel({p: [None] + [100, -95, 120, -90, 115] * 30 for p in PRODUCTS}, 136)
    for p in PRODUCTS:
        vote = signals(p, f, curr, 4)
        assert tuple(vote) == IDEAS and all(s in (0, 1, -1) for s, fast in vote.values())
        assert specific(p, f, curr, 4) == vote["specific"]
    p = PRODUCTS[0]
    curr[p].update(percentile=0.95, z20=1.4, z60=1.7, z120=2.3, rank=1)
    v = signals(p, f, curr, 4)
    assert v["trend"] == (1, False) and v["avoid"][0] == v["switch"][0] == 0
    assert v["follow"] == (1, False)
