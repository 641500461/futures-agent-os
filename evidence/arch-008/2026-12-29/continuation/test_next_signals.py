"""Both sides of every decision with a perturbation of a necessary fact."""

from collections import defaultdict
import pytest
import next_rules as r


EXAMPLES = {
    "CU1": (-1, dict(c05=-1, efficient=True), "efficient"),
    "CU2": (1, dict(c05=1, week=1, average=1), "week"),
    "CU3": (-1, dict(c05=-1, nightbreak=-1), "nightbreak"),
    **{f"CU{i}": (1, dict(c05=1), "c05") for i in range(4, 9)},
    "CF1": (-1, dict(am=-1, through=-1, oi=1, volume=True), "volume"),
    "CF2": (1, dict(last=1, fail=1, first=1, oi=-1), "fail"),
    "CF3": (-1, dict(week=-1, last=-1, held=-1), "held"),
    "CF4": (1, dict(last=1, prior=-1, weighted=1, from_side=-1), "from_side"),
    "CF5": (-1, dict(last=-1, through=-1, surge=True, push=1), "surge"),
    "CF6": (1, dict(last=1, edge=1, flush=1, oi=-1), "oi"),
    "CF7": (-1, dict(last=-1, yesterday=-1, trend=-1, quiet=True), "quiet"),
    "CF8": (1, dict(change=1, week=1, trend=1, am=-1, weighted=1, early=-1), "change"),
    "PP1": (1, dict(week=1, ready=True, now=1, am=1, touch=True, slope=0), "touch"),
    "PP2": (1, dict(ready=True, basis=-1, now=1, change=1, above=1), "ready"),
    "PP3": (1, dict(basis=-1, slope=1, trend=-1, change=1, mid=1, oi=-1), "oi"),
    "PP4": (1, dict(ready=True, change=1, relative=1, level=1, oi=1), "relative"),
    "PP5": (1, dict(ready=True, quiet=True, peak=1, oi=1), "ready"),
    "PP6": (1, dict(week=1, trend=1, slope=1, through=1, change=1), "trend"),
    "PP7": (1, dict(ready=True, early=-1, change=1, far=1, last=1), "far"),
    "PP8": (1, dict(top=1, volume=True, oi=1, slope=1), "top"),
}


@pytest.mark.parametrize("key", r.SPECS)
def test_exact_signal(key):
    rule = r.SPECS[key]
    sign, features, remove = EXAMPLES[key]
    values = defaultdict(int, features)
    assert r.vote(rule["p"], rule["slot"], values)[key] == sign
    values[remove] = 0
    assert key not in r.vote(rule["p"], rule["slot"], values)


def test_curve_matching_only_for_a_live_spread():
    z = defaultdict(
        int,
        ready=False,
        change=1,
        through=1,
        week=1,
        trend=1,
        slope=1,
        oi=1,
        top=1,
        volume=True,
        quiet=True,
        peak=1,
        far=1,
        early=-1,
        last=1,
    )
    assert r.vote(r.PP, "D", z) == {"PP6": 1, "PP8": 1}
    z["ready"] = True
    assert r.vote(r.PP, "D", z) == {k: 1 for k in ("PP5", "PP6", "PP7", "PP8")}


def test_cotton_weighted_cross_uses_each_observed_close():
    candles = [[0] * 5 + [price, vol] for price, vol in [(40, 10), (60, 5), (50, 1)]]
    assert r.vwap_side(candles) == 1
    candles[0][-1] = 5
    assert r.vwap_side(candles) == 0
    candles[1][-1] = 10
    assert r.vwap_side(candles) == -1
