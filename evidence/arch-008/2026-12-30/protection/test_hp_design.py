"""Checks that do not inspect returns for preselection or final evaluation."""

from collections import defaultdict
from types import SimpleNamespace

import pytest
import hp_rules as r
import hp_windows as w
from hp_blocks import layout
from hp_compare import comparisons
from hp_book import PREFIX, sort_key
from hp_select import screen
from hp_eval import NOMINAL, DIFF, LAG


def test_scope_including_failed_hypotheses_and_sizing():
    pairs = list(comparisons())
    assert len(pairs) == len(set((k, rule) for k, rule, *_ in pairs)) == 104
    assert all(left != right and left in r.BENCH and right in r.BENCH for _, _, left, right in pairs)
    assert all(r.PRODUCT[left] == r.PRODUCT[right] for _, _, left, right in pairs)
    assert {q for kind, q, *_ in pairs if kind == "pair"} == set(r.SUPPLEMENT)
    assert all({q for h, q, *_ in pairs if h == k} == set(r.COPPER) for k in ("friday", "c05"))
    assert len(r.OLD) == 5 and NOMINAL >= 5000 + 4 * len(r.BENCH) and DIFF >= 6000 + 4 * len(pairs)
    assert PREFIX == 16 and len(w.ORDERED) == 92
    assert all(p not in r.PRODUCT.values() for p in (r.Y, r.HOG))
    assert r.PLAN["controls"]["no_portfolio_additions"]


def test_priority_is_stable_under_tie_and_entry_price():
    def slot(k, at, risk):
        return SimpleNamespace(k=k, cut=at, risk=risk, p=r.PRODUCT[k])

    for k in r.SUPPLEMENT:
        baseline = r.ANCHOR[r.PRODUCT[k]]
        assert sort_key(slot(k, 600, 1)) > sort_key(slot(baseline, 600, 99999))
        assert sort_key(slot(k, 600, 1)) < sort_key(slot(baseline, 601, 99999))


def test_phases_are_cumulative_without_turnover_target():
    a = dict(trades=12, positive_years=2, ex1=1, safe=True, delay=dict.fromkeys(LAG, 2))
    b = dict(trades=2, net=1, safe=True, delay=dict.fromkeys(LAG, -1))
    assert not screen(a, b)
    assert screen({**a, "trades": 11}, b) == ["discovery_sample"]
    assert screen(a, {**b, "net": 0}) == ["check_net"]
    assert screen({**a, "ex1": 0}, b) == ["without_best"]
    for key in LAG:
        delay = {**b["delay"], key: -2}
        assert screen(a, {**b, "delay": delay}) == ["all_delays"]


@pytest.mark.parametrize("y,n,offsets", [(2021, 5, 187), (2023, 3, 206), (2025, 1, 226)])
def test_no_overlap_within_one_partition(y, n, offsets):
    batches = list(layout(r.FIRST[y]))
    assert len(batches) == offsets
    assert all(len(batch) == n and all(b - a == w.SIZE for a, b in zip(batch, batch[1:])) for batch in batches)
    assert batches[0][0] == r.FIRST[y] and batches[-1][-1] == len(r.DAYS) - w.SIZE


def test_open_interest_today_and_preceding_five_sessions_are_separate():
    z = defaultdict(int, trend=-1, build=1, oi=-1, b5=-1, b1=-1, am=-1, vs=-1)
    extra = dict(rise3=0, lighter=0, prior_fail=0, cross5=0)
    assert r.intent(r.CF, z, extra) == ["CB1"]
    z["oi"] = 1
    assert r.intent(r.CF, z, extra) == ["CS5", "CB1", "CB2", "CB4", "CBU", "CWU"]
    z["build"] = 0
    assert r.intent(r.CF, z, extra) == ["CB2"]
    z["b5"] = 0
    assert r.intent(r.CF, z, {**extra, "rise3": 1}) == ["CW1", "CW4", "CWU"]


def test_pp_two_votes_on_one_day_share_one_union_clock():
    z = defaultdict(int, d10=1, night=-1, am=1, vs=1, d5=-1, sweep=1)
    assert r.intent(r.PP, z, {}) == ["PL3", "PL5", "union"]
    z["vs"] = 0
    assert not r.intent(r.PP, z, {})
    assert r.RAW["P35"] == "union"
    assert r.RAW["P3O"] == r.RAW["P3W"] == "PL3"
    assert r.RAW["P5V"] == r.RAW["P5B"] == "PL5"
