"""Causal invariants for the new filters and their frozen account population."""

from functools import lru_cache
from itertools import product
import pytest
from balance_rules import (
    PP,
    CU,
    HOG,
    CF,
    Y,
    PRODUCTS,
    PLAN,
    SPECS,
    POINTS,
    RULES,
    PAIRS,
    admitted,
    select,
    allow_curve,
    first_exit,
    resolve,
    build,
    history,
    unpack,
)


@lru_cache(maxsize=1)
def data():
    return build()


def test_named_frozen_panel_and_all_contrasts_are_unique():
    assert len(SPECS) == 99
    assert len({(s.rules, s.slots, s.tier, s.opposite) for s in SPECS.values()}) == len(SPECS)
    assert len(PAIRS) == 184 and len({frozenset((a, b)) for _, a, b in PAIRS}) == len(PAIRS)
    pair, four, five = (SPECS[k] for k in POINTS)
    assert four.rules == five.without(CU).rules
    assert tuple(p for p, _, _ in four.rules) == (PP, HOG, CF, Y)
    assert tuple(p for p, _, _ in pair.rules) == (HOG, CF)
    assert all(s.slots == 1 and s.tier == 5000 for s in (pair, four, five))
    assert tuple(k for _, k, _ in five.rules) == tuple(PLAN["primary"]["singles"])


@pytest.mark.parametrize("lv,short,long", list(product((-1, 0, 1), repeat=3)))
def test_term_filters_treat_zero_as_specified_and_reject_missing_curve(lv, short, long):
    curve = dict(level=lv, slope5=short, slope20=long, neg=4)
    assert allow_curve("veto5", curve) == (lv != 1 or short != 1)
    assert allow_curve("veto20", curve) == (lv != 1 or long != 1)
    assert allow_curve("confirm5", curve) == (lv < 0 and short <= 0)
    assert allow_curve("weak_both", curve) == (short <= 0 and long <= 0)
    assert allow_curve("notpositive", curve) == (lv != 1)
    assert allow_curve("weak5", curve) == (short != 1)
    assert allow_curve("persist", curve) == (lv < 0)
    assert not allow_curve("persist", {**curve, "neg": 3})
    assert not allow_curve("veto5", None)


def test_decision_cannot_depend_on_future_paths():
    class Forbidden(dict):
        def __getitem__(self, k):
            assert k not in ("paths", "cash", "marks", "net")
            return super().__getitem__(k)

    fields = dict(side=-1, distance=21, gap95=21, branch="B0")
    menu = {"CA": Forbidden(fields)}
    before = admitted(CU, "2024-08-16", {"week": -1}, menu)
    after = admitted(CU, "2024-08-16", {"week": -1}, {"CA": {**fields, "paths": {"base": "empty"}}})
    assert before == after
    assert before["CW"][1] == "inherit" and before["CFri"][1] == "CL"
    assert before["CP"][1] == "inherit"
    assert select(CU, "room_entry", "2024-08-16", {}, dict(fields, gap95=22)) == "CL"
    assert select(CU, "weekly", "2024-08-15", {"week": 0}, fields) == "CL"
    assert select(CU, "friday_entry", "2024-08-15", {}, fields) == "inherit"
    assert select(CF, "peer_only", "", {}, fields) == "skip"
    assert select(HOG, "efficient", "", {"strong": False}, fields) == "skip"


@pytest.mark.parametrize("buffer,extra", [(0, 0), (1000, 0), (4000, 3000)])
def test_gap_reserve_changes_planned_loss_only(buffer, extra):
    raw = dict(risk=1050, distance=1000, friction=50, gap95=buffer, buffer=0, paths={})
    for k, v in (("excess_reserve", extra), ("full_reserve", buffer)):
        out = resolve({"CA": raw}, "CA", k)
        assert out == dict(raw, buffer=v, risk=1050 + v)
        assert out["paths"] is raw["paths"]
    assert raw["risk"] == 1050


def test_first_trigger_not_highest_profit_and_missing_attempt_never_fills():
    a = dict(start=0, end=15, reason="shield", marks=[[-30]], costs=[[3]])
    b = dict(start=0, end=45, reason="time", marks=[[300]], costs=[[5]])
    assert first_exit(a, b, {}, False) == a
    assert first_exit({**b, "marks": [[-9000]]}, a, {}, False) == a
    assert first_exit("empty", "empty", {}, False) == "empty"
    with pytest.raises(ValueError, match="SAME_ATTEMPT"):
        first_exit("band", a, {}, False)
    with pytest.raises(ValueError, match="SAME_EXECUTION"):
        first_exit(b, {**b, "marks": [[-30]]}, {}, False)
    with pytest.raises(ValueError, match="GUARD_ONLY"):
        first_exit({**a, "reason": "stop"}, b, {}, False)


def test_archived_events_preserve_signal_identity_and_every_joint_check():
    x, log = data()
    assert len(x.days) == 1446 and len(log) == 1273
    observed = 0
    for i, saved in enumerate(history()):
        for p in PRODUCTS:
            a = saved["markets"][p]
            v = x.signals[p][i]
            if isinstance(a, str):
                assert v is None
                continue
            old = unpack(p, a)
            for key, e in v.items():
                title, parent, method = RULES[p][key]
                assert e["months"] == old[parent]["months"] and e["cut"] == old[parent]["cut"]
                if method == "same":
                    assert e == old[key]
                if p == PP and parent == "SA":
                    assert e == old["SA"] and e["side"] == -1
            if p == CF:
                assert ("FC" in v) == (("FP" in v) ^ ("FB" in v))
            if p == CU and "CR" in v:
                for k, c in v["CR"]["paths"].items():
                    ca, cg = v["CA"]["paths"][k], v["CGP"]["paths"][k]
                    if isinstance(c, str):
                        assert ca == cg == c
                        continue
                    assert c["end"] == min(ca["end"], cg["end"]) and ca["start"] == cg["start"] == c["start"]
                    if k == "base":
                        for stamp, gain, why, room in c.get("checks", []):
                            r = v["CR"]
                            expected = (
                                "shield"
                                if gain is None or gain < r["distance"]
                                else "guard"
                                if gain < r["friction"] or room < r["gap95"]
                                else ""
                            )
                            assert why == expected and stamp % 1440 == 870 and stamp <= c["end"]
                            observed += 1
    assert observed > 0
