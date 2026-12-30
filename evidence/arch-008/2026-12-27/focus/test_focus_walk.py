"""Synthetic causality checks, never used as empirical returns."""

from focus_rules import PP, DAYS, KEYS
from focus_walk import Panel, panel, train, rank, spans, TRAIN_CASES


def test_boundary_prevents_reading_current_or_subsequent_signals():
    class Untouchable:
        def __bool__(self):
            raise AssertionError("test period accessed")

    y = 2023
    data = tuple(False if d[:4] < str(y) else Untouchable() for d in DAYS)
    out = train(PP, Panel(DAYS, {k: data for k in KEYS[PP]}), y)
    assert out["training_days"] == 485 and out["picked"] is None and len(out["inputs"]) == 42
    assert out["through"] == DAYS[484]
    assert all((DAYS[a][:4] < str(y)) == (DAYS[end - 1][:4] < str(y)) for a, _, end, _ in spans())


def test_no_decision_versus_no_signal_and_same_underlying_entry():
    e = dict(signal=1)
    data = [
        dict(day=d, markets={PP: r})
        for d, r in zip(DAYS[:3], ["warm", dict(codes=(), event=None), dict(codes=("F0", "F2"), event=e)], strict=True)
    ]
    x = panel(data, PP)
    assert x.tables["F0"] == (None, False, e)
    assert x.tables["F1"] == (None, False, False)
    assert x.tables["F2"][2] is x.tables["F0"][2]


def test_ranking_uses_worst_cost_and_risk_across_scenarios():
    yes = dict(trades=10, ex1=300000, breach=0, over_cap=0, margin_call=0, incomplete=False, dd=150000)
    ok = {c: yes for c in TRAIN_CASES}

    def change(**values):
        return {**ok, "stress": dict(yes, **values)}

    sample = {
        ("F0", 5000): ok,
        ("F1", 1500): ok,
        ("F2", 3000): change(ex1=90000),
        ("F3", 1000): change(dd=300000),
        ("F5", 1000): change(breach=1),
        ("F6", 1000): change(ex1=0),
    }
    assert rank(sample) == ["F1-1500", "F0-5000", "F3-1000", "F2-3000"]
