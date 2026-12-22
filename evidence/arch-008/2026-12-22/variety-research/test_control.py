import random

import pytest

from control import features, target, lower_bands, make_panel, veto, CONTROL
from intervals import Leg
from pack import unpack
from replay import simulate
from selection import bootstrap
from signals import Snapshot
from reconcile import recalc, stability


def test_no_signal_until_history_and_confirmations():
    h = {"d5": 1, "d20": 1, "d60": 1, "week": -1}
    obs = Snapshot(h, {"late": {"m1": 0, "m5": 0.1, "m15": -0.1}}, 1)
    bits = features(obs)
    assert bits == [1, 1, 1, -1, 1, 1, 0]
    assert target(0, bits, False) == 1
    assert target(-1, bits, True) == 1
    assert target(1, [1, 1, 1, -1, -1, 0, 0], False) == 1
    assert target(1, [1, 1, 1, -1, -1, 0, 0], True) == 0
    assert target(1, [-1, -1, -1, -1, 1, 0, 1], False) == -1
    assert target(1, features(obs._replace(relative=None)), False) == 0
    assert features(obs._replace(bars={})) is None
    assert features(obs._replace(higher={})) is None


@pytest.mark.parametrize("length", [80, 359, 361])
def test_common_draws_and_stricter_bound(length):
    rng = random.Random(741)
    values = [rng.randint(-1200, 1250) for _ in range(length)]
    for b in lower_bands("DCE.lh", values):
        m = bootstrap(values, "DCE.lh", b["block"])
        assert m["low"] == b["primary_low"] >= b["low"]


def test_budget_replays_reentry_instead_of_dropping_losses():
    leg = Leg(5000, 300, 300, 500, 500, 300, 500, 200, 200, 0, 0, 0, 0, -100, 70000, 0)
    book = dict(signals=["trend"], records=[])
    supplement = []
    for i in range(4):
        v = leg._replace(budget=120000 if i == 2 else 70000)
        book["records"].append([f"2025-01-0{i + 1}", "DCE.c2505", 1, 31, "+", {"SW": [v] * 4}])
        supplement.append([[1, 1, 1, 1, 1, 1, 0], None])
    p = "DCE.c"
    panel, signs = make_panel(p, book, supplement)
    assert signs == (1, 1, 1, 1)
    _, t = simulate(p, CONTROL, panel, signs)
    assert t["base"].metrics["trades"] == 1
    original, flow = recalc(p, book, 0, "base")
    assert original["net"] == 14400
    assert all(original[k] == t["base"].metrics[k] for k in original)
    result = veto(p, unpack(p, book), "trend")
    assert result["vetoed_intervals"] == 1 and result["trades"] == 2 and result["net"] == 8800
    assert result["stress"] == 7600
    raw = stability(original, flow, 99866, width=2)
    assert raw["positive"] == 3 and raw["risk_above"] == 0 and raw["max_loss"] == 0
    assert raw["worst_window"] == 4700
    book["records"][2][5]["SW"] = ["unresolved"] * 4
    assert veto(p, unpack(p, book), "trend")["net"] is None
    assert recalc(p, book, 0, "base") == (None, None)


def test_complement_roll_month_and_exit_are_preserved():
    leg = Leg(-100, 300, 300, 500, 500, 300, 500, 200, 200, 0, 0, 0, 0, -120, 70000, 0)
    payment = [leg] * 4
    p = "DCE.c"
    records = [["2026-01-02", "DCE.c2601", 1, 31, "0", {}], ["2026-01-05", "DCE.c2605", 1, 31, "0", {"ON": payment}]]
    data = {"signals": ["on_week"], "records": records}
    b, s = make_panel(p, data, [([1, 1, 1, 1, 1, 1, 1], None), ([1, 1, 1, -1, -1, 1, 0], payment)])
    assert b["2026-01-05"]["from_prior"]["contract"] == "DCE.c2601" and s == (1, 0)
    assert b["2026-01-05"]["from_prior"]["SW"] == payment
    assert b["2026-01-05"]["from_prior"]["ON"] == payment
