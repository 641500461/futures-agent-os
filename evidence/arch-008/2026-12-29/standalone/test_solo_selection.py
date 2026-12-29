"""Each rule has a positive example and a near miss. Selection uses no future reward."""

from collections import defaultdict
from copy import deepcopy
from types import SimpleNamespace

import pytest
import solo_rules as r
from solo_select import rank, screen
from solo_book import LAG, priority, stats, operate, view, new_panel

CASES = {
    "F01": (1, dict(week=1, ten=1, oi=1, volume=True), "volume"),
    "F02": (-1, dict(week=-1, trend=-1, move3=1, ma5=-1, am=-1), "move3"),
    "F03": (1, dict(last=1, fail5=1, oi=0), "last"),
    "F04": (-1, dict(day=-1, edge=-1, quiet=True), "quiet"),
    "F05": (1, dict(last=1, jump50=-1, midpoint=1, am=1), "jump50"),
    "F06": (-1, dict(week=-1, build=1, twenty=-1, after=-1), "build"),
    "F07": (-1, dict(oi=-1, edge=-1, fail=-1, after=-1), "fail"),
    "F08": (1, dict(day=1, oi=1, am=1, after=1), "oi"),
    "F09": (1, dict(oi=0, last=1, move75=-1), "move75"),
    "F10": (-1, dict(trend=-1, ma=-1, cross10=-1, after=-1), "cross10"),
    "C01": (-1, dict(week=-1, jump25=-1, nightbreak=-1, am=-1), "nightbreak"),
    "C02": (-1, dict(jump40=1, half=-1, am=-1, last=-1), "half"),
    "C03": (1, dict(sweep=1, midpoint=1, last=1), "midpoint"),
    "C04": (-1, dict(five=-1, volume=True, quiet=True, oi=1), "volume"),
    "C05": (1, dict(trend=1, move60=1, night=-1, change=1, am=1), "night"),
    "C06": (1, dict(edge=1, night=1, ambreak=1, after=1, change=1), "after"),
    "C07": (-1, dict(change=-1, jump25=1, after=-1, edge=-1), "jump25"),
    "C08": (1, dict(after=1, oi=-1, move100=-1), "oi"),
    "C09": (-1, dict(retest=-1, after=-1), "retest"),
    "C10": (1, dict(trend=1, week=1, tenclose=1, oi=1), "week"),
    "P01": (-1, dict(spread=-1, slope=-1, trend=-1, cross5=-1), "spread"),
    "P02": (1, dict(spread=-1, slope=1, day=1, oi=1), "slope"),
    "P03": (1, dict(spread=1, week=1, cross5=1, slope=0), "cross5"),
    "P04": (-1, dict(am=-1, tail=-1, relief=-1, change=-1), "relief"),
    "P05": (-1, dict(night=-1, am=-1, day=-1, spread=-1, held_low=True), "held_low"),
    "P06": (-1, dict(slope=-1, tenclose=-1, trend=-1, after=-1), "tenclose"),
    "P07": (1, dict(week=-1, down_up=True, oi=-1, last=1, slope=1), "oi"),
    "P08": (-1, dict(slope=-1, near=-1, far=-1, after=-1, ambreak=-1), "far"),
    "P09": (-1, dict(slope=-1, day=-1, oi=1), "oi"),
    "P10": (1, dict(slope=1, quiet=True, five=1), "quiet"),
}


@pytest.mark.parametrize("k", sorted(r.SPECS))
def test_entry_and_near_miss(k):
    rule = r.SPECS[k]
    side, inputs, switch = CASES[k]
    z = defaultdict(int, inputs)
    assert r.vote(rule["p"], rule["slot"], z).get(k) == side
    z[switch] = 0
    assert k not in r.vote(rule["p"], rule["slot"], z)


def good():
    return dict(
        annual={"2021": 1, "2022": 1, "2023": -1},
        positive_years=2,
        ex1=1,
        net=2,
        dd=20,
        trades=12,
        delay={k: 1 for k in LAG},
        safe=True,
    )


def test_screen_boundaries():
    d = good()
    v = dict(good(), trades=2)
    assert screen(d, v) == []
    v["delay"]["combined"] = -1
    assert screen(d, v) == ["all_delays"]
    assert screen(dict(d, positive_years=1, safe=False), v) == ["winning_years", "all_delays", "risk"]
    assert screen(dict(d, ex1=0, trades=11), dict(good(), net=0, trades=1)) == [
        "discovery_sample",
        "without_best",
        "check_sample",
        "check_net",
    ]


def test_ranking_uses_only_past_integer_observations():
    data = {k: deepcopy(good()) for k in r.SPECS}
    data["F01"]["trades"] = 7
    data["F02"]["delay"]["combined"] = 0
    data["F03"]["ex1"] = 0
    data["F04"]["dd"] = 101
    data["F06"]["dd"] = 0
    assert rank(data, 2024)[r.CF][:3] == ["F05", "F06", "F07"]
    data["P10"]["annual"]["2024"] = 111111
    with pytest.raises(ValueError, match="FUTURE"):
        rank(data, 2024)


def test_cut_first_then_core_then_risk():
    def sig(k, cut, risk):
        return SimpleNamespace(k=k, p=r.CF, cut=cut, risk=risk)

    x = [sig("FL", 650, 300), sig("F01", 600, 10), sig("F02", 600, 5), sig("HS", 600, 40000)]
    assert [s.k for s in sorted(x, key=priority)] == ["HS", "F02", "F01", "FL"]


def test_no_signal_no_future():
    t = new_panel(SimpleNamespace(agenda=lambda s: {}))
    t.groups = defaultdict(list)
    w = view(t, ["F01"])
    b = operate(w, "stress", 2024, last=2024, check=True)
    z = stats(b)
    assert z["annual"] == {"2024": 0} and b.cash == r.START and z["safe"]
    assert not b.orders and not z["positive_years"]
